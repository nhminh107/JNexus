package interaction

import (
	"bytes"
	"context"
	"encoding/json"
	"image"
	"image/png"
	"io"
	"net/http"
	"strings"
	"testing"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

type mock func(*http.Request) (*http.Response, error)

func (m mock) RoundTrip(req *http.Request) (*http.Response, error) { return m(req) }
func reply(code int, raw string) *http.Response {
	return &http.Response{StatusCode: code, Body: io.NopCloser(strings.NewReader(raw)), Header: make(http.Header)}
}

func TestOriginAndRedirect(t *testing.T) {
	count := 0
	c := client{"http://shop.local:8080", "session=synthetic", mock(func(req *http.Request) (*http.Response, error) {
		count++
		if req.Header.Get("Cookie") != "session=synthetic" || req.Header.Get("Authorization") != "" {
			t.Fatal("incorrect authentication")
		}
		res := reply(302, "")
		res.Header.Set("Location", "http://mail.local:8080/")
		return res, nil
	})}
	for _, bad := range []string{"http://shop.local:8080@evil/", "http://shop.local:8081/", "http://shop.local:8080.evil/", "https://shop.local:8080/", "http://127.0.0.1/", "file:///etc/passwd", c.origin + "//else", c.origin + "/%5Csecret"} {
		r := &protocol.Request{Args: protocol.Args{URLs: []string{c.origin + "/", bad}}}
		if _, err := c.web(context.Background(), r); err != security.Denied {
			t.Errorf("accepted %s: %v", bad, err)
		}
	}
	if count != 0 {
		t.Fatal("partial batch executed")
	}
	if _, err := c.send(context.Background(), c.origin, "", nil, 200); err != security.Denied || count != 1 {
		t.Fatal("unsafe redirect")
	}
}

func TestWebWriteAndReadBack(t *testing.T) {
	var calls []string
	c := client{"http://erp.local:8080", "session=synthetic", mock(func(req *http.Request) (*http.Response, error) {
		calls = append(calls, req.Method)
		if req.Method == "POST" {
			if req.FormValue("id") != "42" {
				t.Fatal("missing form")
			}
			return reply(200, "ok"), nil
		}
		return reply(200, "<script>hidden</script><form action='/save'><input name='id'><a href='/42'>Done</a></form>synthetic"), nil
	})}
	r := &protocol.Request{Args: protocol.Args{URL: c.origin, Method: "POST", Form: map[string]string{"id": "42"}, VerifyURL: c.origin + "/42"}}
	if _, err := c.web(t.Context(), r); err != security.Denied {
		t.Fatal(err)
	}
	r.WebWrite = true
	if _, err := c.web(t.Context(), r); err != security.Denied {
		t.Fatal(err)
	}
	r.Args.Confirm = true
	result, err := c.web(t.Context(), r)
	b, _ := json.Marshal(result)
	s := string(b)
	if err != nil || strings.Join(calls, ",") != "POST,GET" || strings.Contains(s, "synthetic") || strings.Contains(s, "hidden") || !strings.Contains(s, "Done") || !strings.Contains(s, "/save") {
		t.Fatal("invalid web response")
	}
	count := 0
	c.transport = mock(func(req *http.Request) (*http.Response, error) { count++; return nil, context.DeadlineExceeded })
	if _, err := c.web(t.Context(), r); err != uncertain || count != 1 {
		t.Fatal("write retried")
	}
}

func TestScreen(t *testing.T) {
	var picture bytes.Buffer
	png.Encode(&picture, image.NewRGBA(image.Rect(0, 0, 20, 30)))
	var paths []string
	c := client{guiOrigin, "fake", mock(func(req *http.Request) (*http.Response, error) {
		paths = append(paths, req.URL.Path)
		if req.Header.Get("Authorization") != "Bearer fake" || req.Header.Get("Cookie") != "" {
			t.Fatal("incorrect auth")
		}
		if req.Method == "POST" {
			var p map[string]any
			if json.NewDecoder(req.Body).Decode(&p) != nil || p["type"] != "click" || p["x"] != float64(8) {
				t.Fatal("wrong action")
			}
			return reply(200, "{}"), nil
		}
		return reply(200, picture.String()), nil
	})}
	n := 8
	r := &protocol.Request{Args: protocol.Args{Action: "click", X: &n, Y: &n, WaitMS: 1}}
	out, err := computer(t.Context(), r, &c)
	if err != nil || out["image"] == nil || strings.Join(paths, ",") != "/v1/action,/v1/screenshot" {
		t.Fatal(err, paths)
	}
	for _, a := range []protocol.Args{{Action: "click"}, {Action: "key", Key: "exec"}, {Action: "key", Key: "Return;echo"}, {Action: "type", Text: "a\nb"}, {Action: "exec"}} {
		if _, _, err := plan(a); err == nil {
			t.Fatal("invalid action")
		}
	}
}

func TestGETPageAndHiddenFields(t *testing.T) {
	c := client{"http://shop.local:8080", "session=example", mock(func(*http.Request) (*http.Response, error) {
		return reply(200, `<form><input type="hidden" value="private"><option value="pay">pay</option></form>`+strings.Repeat("đ", 5000)), nil
	})}
	r := &protocol.Request{Args: protocol.Args{URL: c.origin}}
	out, err := c.web(t.Context(), r)
	if err != nil || out["truncated"] != true {
		t.Fatal(err)
	}
	text := out["data"].([]protocol.Object)[0]["text"].(string)
	if strings.Contains(text, "private") || !strings.Contains(text, "value=pay") {
		t.Fatal("bad form summary")
	}
	for out["truncated"] == true {
		pos := out["position"].(protocol.Position)
		if pos.Offset != len(text) {
			t.Fatal("bad offset")
		}
		r.Position = &pos
		out, err = c.web(t.Context(), r)
		if err != nil {
			t.Fatal(err)
		}
		text += out["data"].([]protocol.Object)[0]["text"].(string)
	}
	if strings.Count(text, "đ") != 5000 {
		t.Fatal("pagination lost data")
	}
}
