GO ?= $(if $(wildcard build/go/bin/go),$(CURDIR)/build/go/bin/go,go)
export GOCACHE := $(CURDIR)/build/gocache
export GOPATH := $(CURDIR)/build/gopath
export GOTOOLCHAIN := local
export GOPROXY := off
export GOENV := off
export CGO_ENABLED := 0
export GOOS := linux
export GOARCH ?= amd64

.PHONY: reader test-reader deps
deps:
	cd native && GOPROXY=https://proxy.golang.org $(GO) mod download && $(GO) mod verify

reader: build/jnexus-reader

build/jnexus-reader: $(filter-out %_test.go,$(wildcard native/internal/*/*.go native/cmd/jnexus-tools/*.go)) native/go.mod native/go.sum Makefile
	mkdir -p build
	cd native && $(GO) build -trimpath -ldflags="-s -w" -o ../$@ ./cmd/jnexus-tools

test-reader:
	cd native && $(GO) test ./... && $(GO) vet ./...
