package interaction

import (
	"bytes"
	"context"
	"encoding/json"
	"net/url"
	"os"
	"regexp"
	"strings"
	"unicode/utf8"

	"golang.org/x/net/html"
	"jnexus/internal/document"
	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

var privateField = regexp.MustCompile(`(?i)(session|authorization|cookie|password|secret|token|api[-_]?key|csrf)`)

func compactHTML(body []byte) string {
	z := html.NewTokenizer(bytes.NewReader(body))
	var out strings.Builder
	skip := ""
	for {
		typ := z.Next()
		if typ == html.ErrorToken {
			break
		}
		if skip != "" {
			if typ == html.EndTagToken && z.Token().Data == skip {
				skip = ""
			}
			continue
		}
		switch typ {
		case html.TextToken:
			if text := strings.Join(strings.Fields(string(z.Text())), " "); text != "" {
				out.WriteString(text + " ")
			}
		case html.StartTagToken, html.SelfClosingTagToken:
			tok := z.Token()
			switch tok.Data {
			case "script", "style", "template":
				skip = tok.Data
			case "tr", "p", "div", "br", "li", "h1", "h2":
				out.WriteByte('\n')
			case "td", "th":
				out.WriteString("| ")
			case "a", "form", "button", "input", "select", "option", "img", "textarea":
				out.WriteString("[" + tok.Data)
				hideValue := false
				for _, a := range tok.Attr {
					if (a.Key == "name" || a.Key == "type" || a.Key == "id") && (privateField.MatchString(a.Val) || a.Val == "hidden") {
						hideValue = true
					}
				}
				for _, a := range tok.Attr {
					switch a.Key {
					case "value":
						if !hideValue && !privateField.MatchString(a.Val) {
							out.WriteString(" value=" + a.Val)
						}
					case "href", "action", "src", "method", "name", "type", "placeholder", "id":
						if !privateField.MatchString(a.Val) {
							out.WriteString(" " + a.Key + "=" + a.Val)
						}
					}
				}
				out.WriteString("] ")
			}
		}
	}
	return strings.TrimSpace(out.String())
}

func (c client) describe(res response, limit, offset int) (protocol.Object, int, error) {
	s := string(res.body)
	if strings.Contains(res.kind, "html") || strings.HasPrefix(strings.TrimSpace(s), "<") {
		s = compactHTML(res.body)
	}
	if !utf8.ValidString(s) || strings.ContainsRune(s, 0) {
		s = "[binary]"
	}
	secret := strings.TrimPrefix(c.secret, "session=")
	if secret != "" {
		s = strings.ReplaceAll(s, secret, "[REDACTED]")
	}
	lines := strings.Split(s, "\n")
	for i, line := range lines {
		lines[i] = security.Clean(line)
	}
	s = strings.Join(lines, "\n")
	if offset < 0 || offset > len(s) || protocol.Boundary(s, offset) != offset {
		return nil, 0, protocol.BadCursor
	}
	part := protocol.Portion(s[offset:], limit)
	next := offset + len(part)
	if next == len(s) {
		next = 0
	}
	return protocol.Object{"status": res.status, "text": part}, next, nil
}

func attachment(ctx context.Context, r *protocol.Request, res response) (protocol.Object, error) {
	f, err := os.CreateTemp("", "jnexus-attachment-")
	if err != nil {
		return nil, failed
	}
	defer os.Remove(f.Name())
	defer f.Close()
	if _, err = f.Write(res.body); err != nil {
		return nil, failed
	}
	if _, err = f.Seek(0, 0); err != nil {
		return nil, failed
	}
	if bytes.HasPrefix(res.body, []byte("%PDF-")) {
		if r.Args.Page == 0 {
			r.Args.Page = 1
		}
		return document.PDF(r, ctx, f)
	}
	return document.Image(r, f)
}

func (c client) web(ctx context.Context, r *protocol.Request) (protocol.Object, error) {
	a := r.Args
	if !service(c.origin) {
		return nil, security.Denied
	}
	urls := a.URLs
	if a.URL != "" {
		if len(urls) > 0 {
			return nil, protocol.Invalid
		}
		urls = []string{a.URL}
	}
	if len(urls) == 0 || len(urls) > 6 {
		return nil, protocol.Invalid
	}
	for _, raw := range urls {
		if !c.allowed(raw) {
			return nil, security.Denied
		}
	}
	kind := ""
	var body []byte
	switch a.Method {
	case "", "GET":
		if a.Form != nil || a.JSON != nil || a.VerifyURL != "" || a.Confirm {
			return nil, protocol.Invalid
		}
	case "POST":
		if !r.WebWrite || !a.Confirm || a.URL == "" || !c.allowed(a.VerifyURL) {
			return nil, security.Denied
		}
		if (a.JSON == nil) == (a.Form == nil) {
			return nil, protocol.Invalid
		}
		if a.JSON != nil {
			body, _ = json.Marshal(a.JSON)
			kind = "application/json"
		} else {
			form := url.Values{}
			for k, v := range a.Form {
				form.Set(k, v)
			}
			body = []byte(form.Encode())
			kind = "application/x-www-form-urlencoded"
		}
		urls = append(urls, a.VerifyURL)
	default:
		return nil, security.Denied
	}
	offset := 0
	if r.Position != nil {
		offset = r.Position.Offset
	}
	if offset != 0 && len(urls) != 1 {
		return nil, protocol.BadCursor
	}
	next := 0
	items := []protocol.Object{}
	truncated := false
	ok := true
	for i, raw := range urls {
		if i > 0 {
			kind = ""
			body = nil
		}
		res, err := c.send(ctx, raw, kind, body, 4<<20)
		if err != nil {
			if a.Method == "POST" {
				return nil, uncertain
			}
			return nil, err
		}
		if len(urls) == 1 && res.status == 200 && (strings.HasPrefix(res.kind, "image/") || bytes.HasPrefix(res.body, []byte("%PDF-"))) {
			return attachment(ctx, r, res)
		}
		item, n, err := c.describe(res, 6600/len(urls), offset)
		if err != nil {
			return nil, err
		}
		next = n
		items = append(items, item)
		truncated = truncated || next != 0
		ok = ok && res.status >= 200 && (res.status < 300 || (i == 0 && a.Method == "POST" && res.status <= 303))
	}
	out := protocol.Object{"data": items, "truncated": truncated}
	if ok && next > 0 && len(urls) == 1 {
		out["position"] = protocol.Position{Line: 1, Offset: next}
	}
	if !ok {
		out["ok"] = false
		out["error"] = "http_status"
		if a.Method == "POST" {
			out["error"] = uncertain.Error()
		}
	}
	return out, nil
}
