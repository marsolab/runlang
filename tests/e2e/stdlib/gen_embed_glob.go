//go:build ignore

// Run go run tests/e2e/stdlib/gen_embed_glob.go > tests/e2e/stdlib/embed_glob.json
package main

import (
	"encoding/json"
	"os"
	"path"
	"sort"
)

func main() {
	names := []string{"assets/a-b", "assets/a.txt", "assets/empty", "assets/nested/binary", "assets/nested/.skip", "assets/.hidden", "assets/_private/hide", "assets/_under", "assets/λ file.txt", "assets/β"}
	sort.Strings(names)
	patterns := []string{"", "*", "*/?", "*/??", "*/???", "*/*", "*/*/*", "*/*/???*", "*/*/*/*", "*[/]*", "*[a-z]*", "*/[β-λ]*", "assets/nested/binar?", "assets/*.txt", "assets/[*]", "assets/??.txt", "assets/[λ] file.txt", "assets/\\.hidden", "assets/[a-z]\\-b", "assets/[^.]?????", "assets/[z-a]", "assets/[a!b]*", "assets/[*?]"}
	for _, a := range []string{"a", "λ", ".", "?", "*", "**", "[^.]", "[a-z]", "[α-ω]", "[\\-ab]"} {
		for _, b := range []string{"", "?", "*", ".txt", "*.txt", "*/*", "*/*y", "-b", " file.txt", "[β]", "*/?*"} {
			patterns = append(patterns, "assets/"+a+b)
		}
	}
	out := map[string][]string{}
	for _, p := range patterns {
		found := []string{}
		for _, name := range names {
			ok, e := path.Match(p, name)
			if e != nil {
				panic(e)
			}
			if ok {
				found = append(found, name)
			}
		}
		out[p] = found
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	enc.Encode(out)
}
