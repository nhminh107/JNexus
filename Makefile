GO ?= $(if $(wildcard build/go/bin/go),$(CURDIR)/build/go/bin/go,go)
export GOCACHE := $(CURDIR)/build/gocache
export GOPATH := $(CURDIR)/build/gopath
export GOTOOLCHAIN := local
export GOPROXY := off
export GOENV := off
export CGO_ENABLED := 0
export GOOS := linux
export GOARCH ?= amd64

.PHONY: reader test-reader
reader: build/jnexus-reader

build/jnexus-reader: $(filter-out %_test.go,$(wildcard native/reader/*.go)) native/reader/go.mod Makefile
	mkdir -p build
	cd native/reader && $(GO) build -trimpath -ldflags="-s -w" -o ../../$@ .

test-reader:
	cd native/reader && $(GO) test ./... && $(GO) vet ./...
