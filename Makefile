.PHONY: self-hosted build test test-all test-runtime test-e2e test-examples bench fuzz-lexer fuzz-parser fuzz-pipeline wasm clean
.PHONY: website-install website-dev website-build website-preview
.PHONY: help

# Compiler
build:
	cd run && zig build

self-hosted:
	cd run && python3 bootstrap/native.py

test:
	cd run && zig build test

test-runtime:
	cd run && zig build test-runtime

test-e2e:
	cd run && zig build test-e2e

test-examples:
	cd run && zig build test-examples

test-all: test test-runtime test-e2e test-examples

bench:
	cd run && zig build bench

fuzz-lexer:
	cd run && zig build fuzz-lexer

fuzz-parser:
	cd run && zig build fuzz-parser

fuzz-pipeline:
	cd run && zig build fuzz-pipeline

wasm:
	cd run && zig build wasm

clean:
	cd run && rm -rf zig-out zig-cache .zig-cache

# Website
website-dev:
	cd website && bun run dev

website-build:
	cd website && bun run build

website-preview:
	cd website && bun run preview

website-install:
	cd website && bun install

# Help
help:
	@echo "Compiler:"
	@echo "  make build          - Install Run under run/zig-out using Zig for the seed"
	@echo "  make self-hosted    - Install Run under run/run-out from a single host C invocation"
	@echo "  make test           - Run compiler and runtime tests"
	@echo "  make test-runtime   - Run runtime tests"
	@echo "  make test-e2e       - Run end-to-end compiler tests"
	@echo "  make test-examples  - Build all example programs"
	@echo "  make test-all       - Run all tests"
	@echo "  make bench          - Run benchmarks"
	@echo "  make fuzz-lexer     - Fuzz the lexer"
	@echo "  make fuzz-parser    - Fuzz the parser"
	@echo "  make fuzz-pipeline  - Fuzz the full pipeline"
	@echo "  make wasm           - Build WASM module for web playground"
	@echo "  make clean          - Remove build artifacts"
	@echo ""
	@echo "Website:"
	@echo "  make website-install - Install website dependencies (bun)"
	@echo "  make website-dev     - Start dev server (localhost:4321)"
	@echo "  make website-build   - Production build"
	@echo "  make website-preview - Preview production build"
