package runtime

import (
	"os"
	"runtime"
	"syscall"
	"unsafe"
)

const workerID = 62001
const sandboxFailure = 125

// Bootstrap runs only in the child, after chroot, chdir and dropping groups,
// uid and gid. Pin the OS thread from filter installation through execve.
func Bootstrap() {
	runtime.LockOSThread()
	if len(os.Args) != 4 || os.Getuid() != workerID || os.Getgid() != workerID {
		os.Exit(sandboxFailure)
	}
	var argv []string
	switch os.Args[2] {
	case "bash":
		argv = []string{"/bin/bash", "--noprofile", "--norc", "-o", "pipefail", "-c", os.Args[3]}
	case "execute_code":
		argv = []string{"/usr/local/bin/python3", "-X", "utf8", "-I", "-S", "-B", "-c", os.Args[3]}
	default:
		os.Exit(sandboxFailure)
	}
	const nproc = 6 // RLIMIT_NPROC on Linux amd64
	limits := map[int]uint64{
		syscall.RLIMIT_CPU: 3, syscall.RLIMIT_AS: 128 << 20, syscall.RLIMIT_FSIZE: maxFile,
		syscall.RLIMIT_CORE: 0, syscall.RLIMIT_NOFILE: 48, nproc: 8,
	}
	for kind, value := range limits {
		if syscall.Setrlimit(kind, &syscall.Rlimit{Cur: value, Max: value}) != nil {
			os.Exit(sandboxFailure)
		}
	}
	env := []string{"PATH=/bin:/usr/local/bin", "LANG=C", "HOME=/work", "LC_ALL=C"}
	if !restrict() {
		os.Exit(sandboxFailure)
	}
	syscall.Exec(argv[0], argv, env)
	os.Exit(sandboxFailure)
}

// Default deny. Only ordinary fork is needed for pipelines. No networking,
// IPC, namespaces, process-group changes, signalling peers or tracing.
func restrict() bool {
	const (
		load       = 0x20
		equal      = 0x15
		bits       = 0x45
		ret        = 0x06
		archAMD64  = 0xc000003e
		allow      = 0x7fff0000
		deny       = 0x00050000 | uint32(syscall.EPERM)
		noNewPrivs = 38
		seccomp    = 22
		filter     = 2
	)
	rules := []syscall.SockFilter{
		{Code: load, K: 4}, {Code: equal, K: archAMD64, Jt: 1}, {Code: ret, K: deny},
		{Code: load, K: 0},
		{Code: equal, K: syscall.SYS_CLONE, Jf: 4},
		{Code: load, K: 16},
		{Code: bits, K: ^uint32(syscall.CLONE_CHILD_SETTID | syscall.CLONE_CHILD_CLEARTID | 0xff), Jt: 1},
		{Code: ret, K: allow}, {Code: ret, K: deny},
		// libc reads limits using prlimit64(0, ...).
		{Code: equal, K: syscall.SYS_PRLIMIT64, Jf: 4},
		{Code: load, K: 16}, {Code: equal, K: 0, Jf: 1}, {Code: ret, K: allow}, {Code: ret, K: deny},
	}
	for _, nr := range []uint32{
		syscall.SYS_READ, syscall.SYS_WRITE, syscall.SYS_READV, syscall.SYS_WRITEV, syscall.SYS_PREAD64,
		syscall.SYS_PWRITE64, syscall.SYS_LSEEK, syscall.SYS_CLOSE, syscall.SYS_OPEN, syscall.SYS_OPENAT,
		syscall.SYS_STAT, syscall.SYS_LSTAT, syscall.SYS_FSTAT, syscall.SYS_NEWFSTATAT, 332, // statx
		syscall.SYS_ACCESS, syscall.SYS_FACCESSAT, 439, // faccessat2
		syscall.SYS_GETDENTS, syscall.SYS_GETDENTS64, syscall.SYS_READLINK, syscall.SYS_READLINKAT,
		syscall.SYS_CHDIR, syscall.SYS_FCHDIR, syscall.SYS_GETCWD, syscall.SYS_UMASK,
		syscall.SYS_FTRUNCATE, syscall.SYS_TRUNCATE, syscall.SYS_FSYNC, syscall.SYS_FDATASYNC,
		syscall.SYS_DUP, syscall.SYS_DUP2, syscall.SYS_DUP3, syscall.SYS_FCNTL,
		syscall.SYS_PIPE, syscall.SYS_PIPE2, syscall.SYS_POLL, syscall.SYS_PPOLL, syscall.SYS_SELECT, syscall.SYS_PSELECT6,
		syscall.SYS_MMAP, syscall.SYS_MPROTECT, syscall.SYS_MUNMAP, syscall.SYS_MREMAP, syscall.SYS_BRK, syscall.SYS_MADVISE,
		syscall.SYS_GETUID, syscall.SYS_GETGID, syscall.SYS_GETEUID, syscall.SYS_GETEGID, syscall.SYS_GETGROUPS,
		syscall.SYS_GETPID, syscall.SYS_GETPPID, syscall.SYS_GETTID, syscall.SYS_GETPGRP, syscall.SYS_GETPGID,
		syscall.SYS_GETRLIMIT, syscall.SYS_GETRUSAGE, syscall.SYS_UNAME, syscall.SYS_TIMES,
		syscall.SYS_CLOCK_GETTIME, syscall.SYS_GETTIMEOFDAY, syscall.SYS_TIME, syscall.SYS_CLOCK_NANOSLEEP, syscall.SYS_NANOSLEEP,
		syscall.SYS_RT_SIGACTION, syscall.SYS_RT_SIGPROCMASK, syscall.SYS_RT_SIGRETURN, syscall.SYS_RT_SIGSUSPEND,
		syscall.SYS_RT_SIGPENDING, syscall.SYS_SIGALTSTACK, syscall.SYS_ALARM, syscall.SYS_SETITIMER,
		syscall.SYS_ARCH_PRCTL, syscall.SYS_FUTEX, syscall.SYS_SET_TID_ADDRESS, syscall.SYS_SET_ROBUST_LIST,
		syscall.SYS_SCHED_GETAFFINITY, syscall.SYS_SCHED_YIELD, 318, 334, // getrandom, rseq
		syscall.SYS_FORK, syscall.SYS_VFORK, syscall.SYS_EXECVE, syscall.SYS_WAIT4, syscall.SYS_WAITID,
		syscall.SYS_EXIT, syscall.SYS_EXIT_GROUP,
	} {
		rules = append(rules, syscall.SockFilter{Code: equal, K: nr, Jf: 1}, syscall.SockFilter{Code: ret, K: allow})
	}
	rules = append(rules, syscall.SockFilter{Code: ret, K: deny})
	program := syscall.SockFprog{Len: uint16(len(rules)), Filter: &rules[0]}
	if _, _, err := syscall.RawSyscall6(syscall.SYS_PRCTL, noNewPrivs, 1, 0, 0, 0, 0); err != 0 {
		return false
	}
	_, _, err := syscall.RawSyscall6(syscall.SYS_PRCTL, seccomp, filter, uintptr(unsafe.Pointer(&program)), 0, 0, 0)
	runtime.KeepAlive(rules)
	return err == 0
}
