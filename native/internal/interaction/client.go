package interaction

import (
	"bytes"
	"context"
	"errors"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"syscall"
	"time"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

const guiOrigin = "http://gui.local:8000"

var failed = errors.New("service_error")
var uncertain = errors.New("action_unconfirmed_check_state")

type client struct {
	origin, secret string
	transport      http.RoundTripper
}

func service(origin string) bool {
	switch origin {
	case "http://shop.local:8080", "http://mail.local:8080", "http://erp.local:8080":
		return true
	}
	return false
}

// Only the fixed broker can open task credentials. They never enter a
// command, tool argument, redirect, observation or child environment.
func credential(gui bool) (string, error) {
	app, err := security.OpenPath("/app", true)
	if err != nil {
		return "", security.Denied
	}
	defer app.Close()
	name := ".session"
	if gui {
		name = ".gui_token"
	}
	fd, err := syscall.Openat(int(app.Fd()), name, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC|syscall.O_NONBLOCK, 0)
	if err != nil {
		return "", security.Denied
	}
	f := os.NewFile(uintptr(fd), name)
	defer f.Close()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Nlink != 1 {
		return "", security.Denied
	}
	b, err := io.ReadAll(io.LimitReader(f, 4097))
	s := strings.TrimSpace(string(b))
	if err != nil || len(b) > 4096 || s == "" || strings.ContainsAny(s, "\r\n\x00 ;") || (!gui && (!strings.HasPrefix(s, "session=") || s == "session=")) {
		return "", security.Denied
	}
	return s, nil
}

func (c client) allowed(raw string) bool {
	u, err := url.Parse(raw)
	return err == nil && u.Scheme == "http" && u.User == nil && u.Opaque == "" && u.Fragment == "" &&
		"http://"+u.Host == c.origin && (service(c.origin) || c.origin == guiOrigin) &&
		!strings.ContainsAny(u.Path, "\\\r\n\x00") && !strings.HasPrefix(u.Path, "//")
}

type response struct {
	body   []byte
	status int
	kind   string
}

func (c client) send(ctx context.Context, raw, kind string, body []byte, limit int64) (response, error) {
	if !c.allowed(raw) {
		return response{}, security.Denied
	}
	method := "GET"
	if kind != "" {
		method = "POST"
	}
	req, err := http.NewRequestWithContext(ctx, method, raw, bytes.NewReader(body))
	if err != nil {
		return response{}, protocol.Invalid
	}
	if kind != "" {
		req.Header.Set("Content-Type", kind)
	}
	if c.origin == guiOrigin {
		req.Header.Set("Authorization", "Bearer "+c.secret)
	} else {
		req.Header.Set("Cookie", c.secret)
	}
	// RoundTrip never follows redirects. A fresh transport has no proxy or cookies.
	res, err := c.transport.RoundTrip(req)
	if err != nil {
		return response{}, failed
	}
	defer res.Body.Close()
	b, err := io.ReadAll(io.LimitReader(res.Body, limit+1))
	if err != nil {
		return response{}, failed
	}
	if int64(len(b)) > limit {
		return response{}, protocol.Oversized
	}
	if res.StatusCode >= 300 && res.StatusCode < 400 {
		location, e := req.URL.Parse(res.Header.Get("Location"))
		if e != nil || !c.allowed(location.String()) {
			return response{}, security.Denied
		}
		b = []byte("Redirect: " + location.RequestURI())
		res.Header.Set("Content-Type", "text/plain")
	}
	return response{b, res.StatusCode, res.Header.Get("Content-Type")}, nil
}

func Run(ctx context.Context, r *protocol.Request) (protocol.Object, error) {
	cwd, err := os.Getwd()
	if err != nil || cwd != "/" {
		return nil, security.Denied
	}
	if _, err = os.Stat("/.dockerenv"); err != nil {
		return nil, security.Denied
	}
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	if r.Name == "computer" && r.Desktop == "x11" {
		return computer(ctx, r, nil)
	}
	gui := r.Name == "computer" && r.Desktop == "gui"
	if !gui && !(r.Name == "web" && r.Desktop == "" && service(r.Origin)) {
		return nil, security.Denied
	}
	secret, err := credential(gui)
	if err != nil {
		return nil, err
	}
	c := client{r.Origin, secret, &http.Transport{DisableKeepAlives: true, MaxResponseHeaderBytes: 65536}}
	if gui {
		c.origin = guiOrigin
		return computer(ctx, r, &c)
	}
	return c.web(ctx, r)
}
