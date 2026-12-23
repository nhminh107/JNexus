package interaction

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"image/png"
	"io"
	"os/exec"
	"regexp"
	"strconv"
	"strings"
	"time"

	"jnexus/internal/protocol"
)

var keyName = regexp.MustCompile(`^((ctrl|shift)\+){0,2}([a-zA-Z0-9]|Tab|Return|Enter|Escape|BackSpace|Delete|Home|End|Left|Right|Up|Down|space|Page_Up|Page_Down)$`)

func point(x, y *int) bool {
	return x != nil && y != nil && *x >= 0 && *x < 4096 && *y >= 0 && *y < 4096
}

func plan(a protocol.Args) (protocol.Object, []string, error) {
	payload := protocol.Object{"type": a.Action}
	var command []string
	switch a.Action {
	case "screenshot":
	case "click", "double_click", "drag", "scroll":
		if !point(a.X, a.Y) {
			return nil, nil, protocol.Invalid
		}
		payload["x"], payload["y"] = *a.X, *a.Y
		command = []string{"mousemove", strconv.Itoa(*a.X), strconv.Itoa(*a.Y)}
		switch a.Action {
		case "click":
			command = append(command, "click", "1")
		case "double_click":
			command = append(command, "click", "--repeat", "2", "1")
		case "drag":
			if !point(a.X2, a.Y2) {
				return nil, nil, protocol.Invalid
			}
			payload["x2"], payload["y2"] = *a.X2, *a.Y2
			command = append(command, "mousedown", "1", "mousemove", strconv.Itoa(*a.X2), strconv.Itoa(*a.Y2), "mouseup", "1")
		case "scroll":
			if a.DY == 0 || a.DY > 10 || a.DY < -10 {
				return nil, nil, protocol.Invalid
			}
			payload["dy"] = a.DY
			button, count := "5", a.DY
			if count < 0 {
				button, count = "4", -count
			}
			command = append(command, "click", "--repeat", strconv.Itoa(count), button)
		}
	case "key":
		if !keyName.MatchString(a.Key) {
			return nil, nil, protocol.Invalid
		}
		payload["key"] = a.Key
		key := a.Key
		if key == "Enter" {
			key = "Return"
		}
		command = []string{"key", key}
	case "type":
		if len(a.Text) == 0 || len(a.Text) > 4096 || strings.ContainsAny(a.Text, "\x00\r\n") {
			return nil, nil, protocol.Invalid
		}
		payload["text"] = a.Text
		command = []string{"type", "--delay", "1", "--", a.Text}
	default:
		return nil, nil, protocol.Invalid
	}
	return payload, command, nil
}

func x11(ctx context.Context, program string, args ...string) ([]byte, error) {
	cmd := exec.CommandContext(ctx, "/usr/bin/"+program, args...)
	cmd.Env = []string{"DISPLAY=:99", "LANG=C.UTF-8", "PATH=/usr/bin:/bin"}
	pipe, err := cmd.StdoutPipe()
	if err != nil || cmd.Start() != nil {
		return nil, failed
	}
	b, err := io.ReadAll(io.LimitReader(pipe, (4<<20)+1))
	if len(b) > 4<<20 {
		cmd.Process.Kill()
	}
	if cmd.Wait() != nil || err != nil || len(b) > 4<<20 {
		return nil, failed
	}
	return b, nil
}

func computer(ctx context.Context, r *protocol.Request, c *client) (protocol.Object, error) {
	a := r.Args
	if a.WaitMS < 0 || a.WaitMS > 2500 {
		return nil, protocol.Invalid
	}
	payload, cmd, err := plan(a)
	if err != nil {
		return nil, err
	}
	action := len(cmd) > 0
	if action {
		if c == nil {
			if _, err := x11(ctx, "xdotool", cmd...); err != nil {
				return nil, uncertain
			}
		} else {
			b, _ := json.Marshal(payload)
			res, err := c.send(ctx, guiOrigin+"/v1/action", "application/json", b, 16384)
			if err != nil || res.status < 200 || res.status >= 300 {
				return nil, uncertain
			}
			var result struct{ OK *bool }
			if json.Unmarshal(res.body, &result) == nil && result.OK != nil && !*result.OK {
				return nil, uncertain
			}
		}
	}
	delay := a.WaitMS
	if action && delay == 0 {
		delay = 200
	}
	select {
	case <-ctx.Done():
		return nil, uncertain
	case <-time.After(time.Duration(delay) * time.Millisecond):
	}
	var b []byte
	if c == nil {
		b, err = x11(ctx, "import", "-window", "root", "png:-")
	} else {
		var res response
		res, err = c.send(ctx, guiOrigin+"/v1/screenshot", "", nil, 4<<20)
		if res.status != 200 {
			err = failed
		}
		b = res.body
	}
	cfg, e := png.DecodeConfig(bytes.NewReader(b))
	if err != nil || e != nil || cfg.Width > 4096 || cfg.Height > 4096 || cfg.Width*cfg.Height > 4000000 {
		if action {
			return nil, uncertain
		}
		return nil, failed
	}
	if _, e = png.Decode(bytes.NewReader(b)); e != nil {
		return nil, failed
	}
	return protocol.Object{"image": base64.StdEncoding.EncodeToString(b), "data": protocol.Object{
		"width": cfg.Width, "height": cfg.Height, "action": a.Action,
	}}, nil
}

func Capabilities(r *protocol.Request) []string {
	if r.Desktop == "gui" || r.Desktop == "x11" {
		return []string{"computer"}
	}
	if r.Desktop == "" && service(r.Origin) {
		return []string{"web"}
	}
	return nil
}
