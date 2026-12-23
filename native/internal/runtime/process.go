package runtime

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"slices"
	"strings"
	"syscall"
	"time"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

var unavailable = errors.New("sandbox_unavailable")

func Capabilities(r *protocol.Request) []string {
	if !sessionID.MatchString(r.RuntimeID) || os.Geteuid() != 0 {
		return nil
	}
	if _, err := os.Stat("/.dockerenv"); err != nil {
		return nil
	}
	cwd, err := os.Getwd()
	if err != nil || cwd != "/" {
		return nil
	}
	status, err := os.ReadFile("/proc/self/status")
	if err != nil {
		return nil
	}
	_, rest, ok := strings.Cut(string(status), "CapEff:")
	var caps uint64
	const needed = 1<<18 | 1<<7 | 1<<6 | 1 // SYS_CHROOT, SETUID, SETGID, CHOWN
	if !ok {
		return nil
	}
	if _, err := fmt.Sscanf(rest, "%x", &caps); err != nil || caps&needed != needed {
		return nil
	}
	if len(r.Files)+len(r.Dirs)+len(r.Patterns) == 0 {
		if len(r.Outputs) > 0 && (r.Desktop != "" || r.Origin != "") {
			return []string{"apply_patch"}
		}
		return nil
	}
	names := []string{"apply_patch"}
	if _, err := os.Stat("/usr/bin/bash"); err == nil {
		names = append(names, "bash")
	}
	if _, err := os.Stat("/usr/local/lib/python3.12/encodings"); err == nil {
		if _, err := os.Stat("/usr/local/bin/python3"); err == nil {
			names = append(names, "execute_code")
		}
	}
	return names
}

func Run(ctx context.Context, r *protocol.Request) (protocol.Object, error) {
	if !slices.Contains(Capabilities(r), r.Name) {
		return nil, unavailable
	}
	work, err := workDir(r.RuntimeID)
	if err != nil {
		return nil, err
	}
	defer work.Close()
	if r.Name == "apply_patch" {
		return patch(r, work)
	}
	a := r.Args
	script := a.Command
	if r.Name == "execute_code" {
		if a.Language != "python" && a.Language != "python3" {
			return nil, protocol.Invalid
		}
		script = a.Code
	}
	if strings.TrimSpace(script) == "" || len(script) > 65536 || strings.ContainsRune(script, 0) || len(a.Inputs) > 128 || a.TimeoutMS < 0 || a.TimeoutMS > 12000 {
		return nil, protocol.Invalid
	}
	cwd := a.WorkingDirectory
	if cwd == "" {
		cwd = "/app"
	}
	if cwd != "/work" && !r.Allowed(cwd, true, true) {
		return nil, security.Denied
	}
	var t *targetFile
	if a.OutputPath != "" {
		t, err = target(r, work, a.OutputPath)
		if err != nil {
			return nil, err
		}
		if t.dir != nil && t.dir != work {
			defer t.dir.Close()
		}
	}
	base, err := os.MkdirTemp("/tmp", "jnexus-jail-")
	if err != nil {
		return nil, unavailable
	}
	defer os.RemoveAll(base)
	j := jail{root: base + "/root", libraries: map[string]bool{}}
	if j.install(r.Name) != nil {
		return nil, unavailable
	}
	if err := j.inputs(r, work); err != nil {
		return nil, err
	}
	if info, err := os.Stat(j.root + cwd); err != nil || !info.IsDir() {
		return nil, os.ErrNotExist
	}
	dst := j.root + a.OutputPath
	if t != nil {
		// An output grant does not grant read access to a prior task file.
		initial := t.original
		if t.dir != work {
			initial = nil
		}
		if os.WriteFile(dst, initial, 0600) != nil || os.Chown(dst, workerID, workerID) != nil {
			return nil, unavailable
		}
	}
	timeout := time.Duration(a.TimeoutMS) * time.Millisecond
	if timeout == 0 {
		timeout = 5 * time.Second
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	result, err := j.execute(ctx, r.Name, script, cwd)
	if err != nil || result["error"] != nil || t == nil {
		return result, err
	}
	data, err := os.ReadFile(dst)
	if err != nil {
		return nil, protocol.ReadError
	}
	if (!t.exists || t.dir != work) && len(data) == 0 {
		return nil, errors.New("empty_output")
	}
	if ctx.Err() != nil {
		return nil, errors.New("tool_timeout")
	}
	if err := t.publish(data, false); err != nil {
		return nil, err
	}
	r.Args.Path = a.OutputPath
	return result, nil
}

type capture struct {
	buf       bytes.Buffer
	truncated bool
}

func (c *capture) Write(p []byte) (int, error) {
	n := min(len(p), 16384-c.buf.Len())
	c.buf.Write(p[:n])
	if n < len(p) {
		c.truncated = true
	}
	return len(p), nil
}
func (c *capture) text() string {
	s := security.Clean(strings.ToValidUTF8(c.buf.String(), "�"))
	part := protocol.Portion(s, 3200)
	if len(part) < len(s) {
		c.truncated = true
	}
	return part
}

func (j jail) execute(ctx context.Context, tool, script, cwd string) (protocol.Object, error) {
	// Reap orphaned pipeline members even when the container's PID 1 is not an init.
	const childSubreaper = 36
	if _, _, err := syscall.Syscall6(syscall.SYS_PRCTL, childSubreaper, 1, 0, 0, 0, 0); err != 0 {
		return nil, unavailable
	}
	cmd := exec.CommandContext(ctx, "/bootstrap", "--sandbox-worker", tool, script)
	cmd.Dir = cwd
	cmd.Env = []string{"GOMAXPROCS=1"}
	cmd.SysProcAttr = &syscall.SysProcAttr{
		Chroot:     j.root,
		Credential: &syscall.Credential{Uid: workerID, Gid: workerID, Groups: []uint32{}},
		Setpgid:    true, Pdeathsig: syscall.SIGKILL,
	}
	var stdout, stderr capture
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	killGroup := func() error { return syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) }
	cmd.Cancel = killGroup
	cmd.WaitDelay = 200 * time.Millisecond
	start := time.Now()
	if err := cmd.Start(); err != nil {
		return nil, unavailable
	}
	err := cmd.Wait()
	killGroup()
	for {
		_, waitErr := syscall.Wait4(-cmd.Process.Pid, nil, 0, nil)
		if waitErr != nil && waitErr != syscall.EINTR {
			break
		}
	}
	code := cmd.ProcessState.ExitCode()
	data := protocol.Object{"exit_code": code, "elapsed_ms": time.Since(start).Milliseconds(), "stdout": stdout.text(), "stderr": stderr.text()}
	out := protocol.Object{"data": data, "truncated": stdout.truncated || stderr.truncated}
	switch {
	case ctx.Err() != nil:
		out["ok"], out["error"] = false, "tool_timeout"
	case code == sandboxFailure:
		return nil, unavailable
	case err != nil:
		out["ok"], out["error"] = false, "process_failed"
	}
	return out, nil
}
