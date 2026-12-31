import hashlib
import re
import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from .security import normal, private_bytes, require, safe_text, within

Id = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]
Money = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Scopes = Annotated[list[str], Field(min_length=1, max_length=32)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Settings(Strict):
    _profile = PrivateAttr(default=None)
    _revision = PrivateAttr(default="")

    @property
    def profile(self):
        return self._profile

    default_model: str
    concurrency: int = Field(ge=1, le=16)
    job_cny: Money
    day_cny: Money
    max_rounds: int = Field(ge=1, le=100)
    input_tokens: int = Field(gt=0, le=900000)
    output_tokens: int = Field(gt=0, le=300000)
    response_tokens: int = Field(gt=0, le=16384)
    deadline: int = Field(gt=0, le=3600)
    parent_timeout: int = Field(default=600, gt=0, le=3600)
    max_parent_questions: int = Field(default=4, ge=0, le=12)
    http_timeout: int = Field(gt=0, le=180)
    retries: int = Field(ge=0, le=4)
    max_file_bytes: int = Field(gt=0, le=1048576)
    test_timeout: int = Field(gt=0, le=180)
    apple_timeout: int = Field(default=120, ge=1, le=600)
    apple_concurrency: int = Field(default=2, ge=1, le=8)
    model_aliases: dict[str, str] = Field(default_factory=dict)
    pricing_date: str
    prices: dict[str, tuple[Money, Money, Money]]

    @model_validator(mode="after")
    def validate_models(self):
        require(
            all(
                re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", k)
                and k not in self.prices
                and v in self.prices
                for k, v in self.model_aliases.items()
            ),
            "invalid model aliases",
        )
        return self

    @classmethod
    def load(cls, root):
        from .providers import read

        cfg = cls.base(root)
        reg, cfg._revision = read(root, cfg)
        p = cfg._profile = reg.selected
        cfg.prices = p.prices.copy()
        cfg.default_model = p.model
        cfg.pricing_date = p.date
        cfg.model_aliases = p.aliases.copy()
        return cfg

    def same_registry(self, other):
        return self._revision == other._revision

    @classmethod
    def base(cls, root):
        return cls.model_validate(tomllib.loads(private_bytes(root / "config.toml").decode()))


class Scoped(Strict):
    allowed_paths: Scopes

    @field_validator("allowed_paths")
    @classmethod
    def valid_paths(cls, paths):
        return [normal(p) for p in paths]


class AppleProfile(Strict):
    """Registration fixes all options that could select executable build inputs."""

    entry: str
    platform: Literal["macos", "ios-simulator"] = "macos"
    scheme: str | None = None
    test_bundle: str | None = None
    additional_test_bundles: list[str] = Field(default_factory=list, max_length=7)
    additional_schemes: dict[str, list[str]] = Field(default_factory=dict, max_length=8)
    compile_tests: bool = False
    asset_catalogs: list[str] = Field(default_factory=list, max_length=8)
    validate_catalogs_only: bool = False
    png_resources: list[str] = Field(default_factory=list, max_length=32)

    control_device: Literal["iphone", "ipad", "macos"] | None = None
    control_cases: list[str] = Field(default_factory=list, max_length=64)
    cached_packages: dict[str, str] = Field(default_factory=dict, max_length=16)

    @property
    def build_inputs(self):
        return self.asset_catalogs + self.png_resources + list(self.cached_packages)

    @property
    def bundles(self):
        return ([self.test_bundle] if self.test_bundle else []) + self.additional_test_bundles

    def select(self, scheme):
        if scheme is None or scheme == self.scheme:
            return self
        require(scheme in self.additional_schemes, "unregistered Xcode scheme")
        names = self.additional_schemes[scheme]
        return self.model_copy(
            update={
                "scheme": scheme,
                "test_bundle": names[0] if names else None,
                "additional_test_bundles": names[1:],
                "additional_schemes": {},
            }
        )

    @property
    def swiftpm(self):
        return Path(self.entry).name == "Package.swift"

    @property
    def manifest(self):
        if self.swiftpm:
            return self.entry
        return self.entry + (
            "/project.pbxproj" if self.entry.endswith(".xcodeproj") else "/contents.xcworkspacedata"
        )

    @model_validator(mode="after")
    def validate_entry(self):
        normal(self.entry)
        if self.control_device or self.control_cases:
            require(
                self.control_device
                and self.control_cases
                and not self.swiftpm
                and not self.compile_tests
                and len(self.bundles) == 1
                and not self.additional_schemes
                and ((self.control_device == "macos") == (self.platform == "macos")),
                "controls require one hostless Xcode suite and matching device",
            )
            require(
                len(set(self.control_cases)) == len(self.control_cases)
                and all(
                    re.fullmatch(r"[A-Za-z_]\w{0,100}/test\w{0,100}", name, re.ASCII)
                    for name in self.control_cases
                ),
                "specify unique Class/testMethod controls",
            )
        for path, tree in self.cached_packages.items():
            normal(path)
            require(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", tree), "invalid package tree ID")
        resources = self.build_inputs
        require(len(set(resources)) == len(resources), "duplicate resource")
        for name in self.asset_catalogs:
            require(normal(name).endswith(".xcassets"), "invalid asset catalog")
            require(re.fullmatch(r"[\w.-]+\.xcassets", Path(name).name), "invalid catalog name")
        for name in self.png_resources:
            require(
                normal(name).lower().endswith(".png") and not within(name, self.asset_catalogs),
                "invalid PNG resource",
            )
        require(not self.validate_catalogs_only or self.asset_catalogs, "no catalogs to validate")
        if self.swiftpm:
            require(
                self.platform == "macos"
                and self.scheme is None
                and not self.bundles
                and not self.additional_schemes
                and not self.compile_tests
                and not self.validate_catalogs_only,
                "SwiftPM runs on macOS without an Xcode scheme or test bundle",
            )
        else:
            require(self.entry.endswith((".xcodeproj", ".xcworkspace")), "invalid Xcode entry")
            require(bool(self.scheme), "a shared scheme is required")
            require(self.scheme not in self.additional_schemes, "duplicate scheme")
            require(not self.additional_test_bundles or self.test_bundle, "missing first bundle")
            for scheme, bundles in {self.scheme: self.bundles, **self.additional_schemes}.items():
                require(len(set(bundles)) == len(bundles) <= 8, "duplicate or excessive bundles")
                for name in (scheme, *bundles):
                    require(
                        re.fullmatch(r"[\w][\w .+-]{0,99}", name)
                        and ".." not in name
                        and name.strip() == name,
                        "invalid scheme or test bundle name",
                    )
                    normal(name)
                require(not any(b.endswith(".xctest") for b in bundles), "omit .xctest suffix")
        return self


class Target(Strict):
    project_id: Id
    scheme: str | None = Field(default=None, max_length=100)


class Project(Scoped):
    verification_group: Id | None = None
    validator: Literal[
        "python", "content", "browser", "node-cli", "python-cli", "xcuitest", "supervised-ui"
    ] = "python"
    ui_deadline: int | None = Field(default=None, ge=60, le=1800)
    scenario: str | None = None
    scenario_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    build_only: list[str] = Field(default_factory=list, max_length=32)

    @property
    def local_paths(self):
        return self.allowed_paths + self.build_only

    path: Path
    allow_write: bool = False
    allow_tests: bool = False
    allow_build: bool = False
    apple: AppleProfile | None = None
    share_with_deepseek: Literal[True]

    @property
    def repository_key(self):
        st = self.path.stat()
        return f"{st.st_dev}:{st.st_ino}"

    def grant_id(self, root, pid):
        """Re-registering a project does not revive old integration privileges."""
        path = root / "projects" / (pid + ".json")
        st = path.lstat()
        require(Project.load(root, pid) == self, "project authorization changed")
        # Empty extensions must not invalidate historical previews or grants.
        omit = {
            k
            for k in (
                "control_cases",
                "control_device",
                "additional_test_bundles",
                "additional_schemes",
                "compile_tests",
                "asset_catalogs",
                "validate_catalogs_only",
                "png_resources",
                "cached_packages",
            )
            if self.apple and not getattr(self.apple, k)
        }
        record = f"{self.repository_key}:{st.st_ino}:{st.st_mtime_ns}:" + self.model_dump_json(
            exclude=({"apple": omit} if omit else {})
            | {
                k: True
                for k in (
                    "verification_group",
                    "validator",
                    "build_only",
                    "ui_deadline",
                    "scenario",
                    "scenario_sha256",
                )
                if getattr(self, k)
                == Project.model_fields[k].get_default(call_default_factory=True)
            }
        )
        return hashlib.sha256(record.encode()).hexdigest()

    @model_validator(mode="after")
    def validate_runner(self):
        require(
            self.allow_build == bool(self.apple or self.validator in ("xcuitest", "supervised-ui")),
            "Apple profile or xcuitest and --allow-build required together",
        )
        require(
            (self.ui_deadline is not None) == (self.validator == "supervised-ui"),
            "explicit L2 registration required",
        )
        if self.ui_deadline:
            require(
                self.allowed_paths == ["Shared"]
                and set(self.build_only) == {"App", "UITests"}
                and not self.verification_group,
                "L2 uses a dedicated test target",
            )
        interactive = self.validator in (
            "browser",
            "node-cli",
            "python-cli",
            "xcuitest",
            "supervised-ui",
        )
        require(
            interactive == bool(self.scenario) and interactive == bool(self.scenario_sha256),
            "register an immutable scenario for this runner",
        )
        if interactive:
            require(
                self.allow_tests
                and not self.apple
                and not within(normal(self.scenario), self.allowed_paths),
                "tests required and scenario must be separate from model inputs",
            )
            from .worktree import canonical

            require(
                not within(canonical(self.scenario), [canonical(n) for n in self.allowed_paths]),
                "overlapping scenario",
            )
        require(not self.apple or self.validator == "python", "conflicting validation profiles")
        if self.validator in ("xcuitest", "supervised-ui"):
            require(self.build_only, "local-only UI project and tests required")
        require(
            not self.build_only or self.apple or self.validator in ("xcuitest", "supervised-ui"),
            "build-only inputs require Apple profile",
        )
        from .worktree import canonical

        for name in self.build_only:
            for other in self.allowed_paths:
                a, b = canonical(normal(name)), canonical(other)
                require(
                    not within(a, [b]) and not within(b, [a]),
                    "overlapping local and shareable inputs",
                )
        if self.apple:
            if self.apple.control_cases:
                require(
                    self.allow_tests and within(self.apple.manifest, self.build_only),
                    "control tests need local-only build inputs and test authorization",
                )
            require(within(self.apple.manifest, self.local_paths), "build entry outside scope")
            require(
                all(within(x, self.local_paths) for x in self.apple.build_inputs),
                "resource outside project scope",
            )
            require(
                not (self.apple.compile_tests and self.allow_tests),
                "compile-only profile cannot run tests",
            )
            if self.allow_tests and not self.apple.swiftpm:
                require(bool(self.apple.test_bundle), "Xcode tests require --test-bundle")
        return self

    @classmethod
    def load(cls, root, pid):
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", pid), "invalid project")
        path = root / "projects" / (pid + ".json")
        require(path.exists(), "unregistered project")
        p = cls.model_validate_json(private_bytes(path))
        require(
            p.path.is_absolute() and p.path.resolve() == p.path and p.path.is_dir(),
            "project moved or unavailable",
        )
        return p


class Task(Scoped):
    project_id: Id
    task: str = Field(min_length=1, max_length=6000)
    role: str = Field(default="reviewer", min_length=1, max_length=80)
    mode: Literal["read", "write"] = "read"
    model: str | None = None
    budget: Money | None = None
    use_head: bool = False
    snapshot_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    run_tests: bool = False
    run_build: bool = False
    scheme: str | None = Field(default=None, max_length=100)
    test_filter: str | None = Field(default=None, max_length=160)
    write_paths: Scopes | None = None

    def authorize(self, project, cfg):
        if self.write_paths is not None:
            require(
                self.mode == "write"
                and all(within(normal(x), self.allowed_paths) for x in self.write_paths),
                "write_paths must be within readable scope",
            )
        require(
            not self.snapshot_id
            or (self.mode == "read" and not (self.use_head or self.run_tests or self.run_build)),
            "selected snapshot is read-only without execution",
        )
        safe_text(self.task)
        safe_text(self.role)
        require(
            all(within(p, project.allowed_paths) for p in self.allowed_paths),
            "outside registered scope",
        )
        require(self.mode == "read" or project.allow_write, "project is read-only")
        require(not self.run_tests or project.allow_tests, "tests not authorized")
        if project.scenario and self.mode == "write":
            require(
                self.run_tests and self.write_paths,
                "scenario writes require explicit files and tests",
            )
        if project.ui_deadline:
            require(
                self.allowed_paths == project.allowed_paths
                and not self.snapshot_id
                and not self.use_head,
                "L2 requires the complete clean source set",
            )
        if project.validator in ("xcuitest", "supervised-ui"):
            require(not self.run_build, "hosted builds require run_tests only")
            if self.mode == "write":
                require(
                    all(x.endswith(".swift") for x in self.write_paths),
                    "exact Swift files required",
                )
        require(not self.run_build or project.allow_build, "build not authorized")
        require(
            self.scheme is None
            or (project.apple and not project.apple.swiftpm and (self.run_build or self.run_tests)),
            "scheme requires an Xcode action",
        )
        if self.test_filter is not None:
            require(
                self.run_tests
                and project.apple
                and re.fullmatch(
                    r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?(?:/[A-Za-z_]\w*)?", self.test_filter, re.ASCII
                ),
                "test_filter requires Apple tests and a single test identifier",
            )
            safe_text(self.test_filter)
        if project.apple:
            if project.apple.control_cases:
                require(
                    not self.test_filter and (self.mode == "read" or self.run_tests),
                    "all pinned control tests required",
                )
            if self.run_build or self.run_tests:
                selected = project.apple.select(self.scheme)
                require(
                    not self.run_tests or selected.swiftpm or selected.bundles,
                    "scheme has no registered test bundles",
                )
                require(
                    all(
                        within(x, self.allowed_paths + project.build_only)
                        for x in selected.build_inputs
                    ),
                    "resource outside task scope",
                )
                require(
                    within(project.apple.manifest, self.allowed_paths + project.build_only),
                    "build entry outside task scope",
                )
            if self.mode == "write":
                require(self.write_paths, "Apple writes require explicit write_paths")
                from .worktree import canonical

                for path in project.apple.cached_packages:
                    for scope in self.write_paths:
                        require(
                            not within(canonical(path), [canonical(scope)])
                            and not within(canonical(scope), [canonical(path)]),
                            "cached packages are read-only",
                        )
        require((self.model or cfg.default_model) in cfg.prices, "unpriced model")
        require(
            self.budget is None or self.budget <= cfg.job_cny, "job budget exceeds configured limit"
        )
