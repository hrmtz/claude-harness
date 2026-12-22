package guard

import "os"

// Today's guard hands the command to each Python scanner as one argv string
// (`python3 -IBS - "$CMD" "$GUARD_HOOKS"`). When execve refuses that with
// E2BIG, bash exits 126 and the scanner's caller fails closed. The port keeps
// that outcome, with the platform's own limits (argMaxStrlen, argMaxTotal).
//
// shortcut: the hooks directory argument and bash's own `_` variable are
// estimated (hooksDirEstimate); exact only matters within ~100 bytes of a limit.
const hooksDirEstimate = 64

func pythonArgsFit(command string) bool {
	if argMaxStrlen > 0 && len(command)+1 > argMaxStrlen {
		return false
	}
	args := []string{"python3", "-IBS", "-", command}
	total := hooksDirEstimate + 1 + 8
	for _, a := range args {
		total += len(a) + 1 + 8 // string, NUL and its argv pointer
	}
	for _, e := range os.Environ() {
		total += len(e) + 1 + 8
	}
	return total <= argMaxTotal()
}
