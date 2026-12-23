//go:build darwin

package guard

import "syscall"

func statMtimeNs(st *syscall.Stat_t) int64 { return st.Mtimespec.Sec*1e9 + st.Mtimespec.Nsec }
