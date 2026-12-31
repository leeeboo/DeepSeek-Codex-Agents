// Round elapsed milliseconds to the nearest second, carrying into hours.
package main

import "fmt"

func main() {
	var ms int64
	if _, err := fmt.Scan(&ms); err != nil || ms < 0 {
		fmt.Println("invalid")
		return
	}
	sec := ms / 1000
	if ms%1000 >= 500 {
		sec++
	}
	fmt.Printf("%02d:%02d:%02d\n", sec/3600, sec/60%60, sec%60)
}
