//go:build linux

package guard

import "syscall"

func statMtimeNs(st *syscall.Stat_t) int64 { return st.Mtim.Sec*1e9 + st.Mtim.Nsec }
