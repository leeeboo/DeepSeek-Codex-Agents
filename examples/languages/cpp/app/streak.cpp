// Longest strictly increasing contiguous streak, with ties ending a run.
#include <algorithm>
#include <iostream>

int main() {
    long long value, previous = 0;
    std::size_t current = 0, best = 0;
    while (std::cin >> value) {
        current = current && value > previous ? current + 1 : 1;
        best = std::max(best, current);
        previous = value;
    }
    std::cout << best << '\n';
}
