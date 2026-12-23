package guard

import "syscall"

// MAX_ARG_STRLEN: 32 pages, one argv or envp string including its NUL.
var argMaxStrlen = 32 * syscall.Getpagesize()

// fs/exec.c: min(6 MiB, RLIMIT_STACK / 4), at least 32 pages.
func argMaxTotal() int {
	limit := uint64(6 << 20)
	var rl syscall.Rlimit
	if syscall.Getrlimit(syscall.RLIMIT_STACK, &rl) == nil && rl.Cur/4 < limit {
		limit = rl.Cur / 4
	}
	if min := uint64(argMaxStrlen); limit < min {
		limit = min
	}
	return int(limit)
}
