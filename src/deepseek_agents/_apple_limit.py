"""Standalone trusted shim. Invoked with python -I -S, never supplied by the repository."""

import os
import resource
import sys

if __name__ == "__main__":
    os.umask(0o077)
    for kind, target in (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_FSIZE, 512 * 1024**2),
        (resource.RLIMIT_CPU, int(sys.argv[1])),
    ):
        # Xcode's build service aborts at startup under a finite RLIMIT_FSIZE.
        # Its sandbox has no arbitrary script execution. Keep the hard cap on
        # SwiftPM and XCTest, and monitor the entire scratch tree for every run.
        if kind == resource.RLIMIT_FSIZE and sys.argv[2] == "xcodebuild":
            continue
        _, hard = resource.getrlimit(kind)
        limit = target if hard == resource.RLIM_INFINITY else min(target, hard)
        resource.setrlimit(kind, (limit, limit))
    # No command can run if the mandatory outer profile fails to load.
    os.execve("/usr/bin/sandbox-exec", ["sandbox-exec", *sys.argv[3:]], os.environ)
