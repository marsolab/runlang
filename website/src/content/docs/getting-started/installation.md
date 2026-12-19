---
title: Installation
description: Install the Run compiler on macOS or Linux
---

## Quick Install

The fastest way to install Run on macOS or Linux is with the install script:

```bash
curl -fsSL https://runlang.dev/install.sh | sh
```

This will detect your platform and install the latest release to `~/.run/bin`.

:::tip
After installation, add `~/.run/bin` to your `PATH` if the installer doesn't do it automatically.
:::

## macOS

### Homebrew (recommended)

The easiest way to install Run on macOS is via Homebrew:

```bash
brew install marsolab/tap/run
```

To upgrade to the latest version:

```bash
brew upgrade run
```

### Install Script

Alternatively, use the install script:

```bash
curl -fsSL https://runlang.dev/install.sh | sh
```

### DMG

Download the latest `.dmg` from the [GitHub Releases](https://github.com/marsolab/runlang/releases) page. Open the disk image and drag the `run` binary to a directory on your `PATH`, such as `/usr/local/bin`.

## Linux

### Install Script

```bash
curl -fsSL https://runlang.dev/install.sh | sh
```

### Debian / Ubuntu (.deb)

Download the `.deb` package from the [GitHub Releases](https://github.com/marsolab/runlang/releases) page, then install it:

```bash
sudo dpkg -i run_<version>_amd64.deb
```

Or install directly with `apt`:

```bash
sudo apt install ./run_<version>_amd64.deb
```

### Fedora / RHEL (.rpm)

Download the `.rpm` package from the [GitHub Releases](https://github.com/marsolab/runlang/releases) page, then install it:

```bash
sudo rpm -i run-<version>.x86_64.rpm
```

Or with `dnf`:

```bash
sudo dnf install ./run-<version>.x86_64.rpm
```

### Arch Linux (AUR)

Run is available in the AUR as `run-lang`:

```bash
yay -S run-lang
```

Or with any other AUR helper of your choice.

### Snap

```bash
sudo snap install run-lang
```

## From Source

Building from source requires [Zig](https://ziglang.org/) version 0.16.0.

```bash
git clone https://github.com/marsolab/runlang.git
cd runlang
zig build
```

The build installs `zig-out/bin/run` alongside its runtime, standard library and tool helper. To install under a directory already on your PATH, choose its parent as the prefix.

```bash
zig build -p ~/.local
~/.local/bin/run --version
```

:::note
Building from source gives you the latest development version, which may include unreleased features and changes.
:::

## Verify Installation

After installing, verify that Run is working:

```bash
run --version
```

You should see output like:

```
run 0.1.0-alpha.1
```

You can also run a quick test:

```bash
cat > hello.run <<'EOF'
package main
use "fmt"
pub fun main() { fmt.println("Hello, World!") }
EOF
run run hello.run
```

## Uninstall

### Homebrew (macOS)

```bash
brew uninstall run
```

### Install Script

Remove the binary and configuration directory:

```bash
rm -rf ~/.run
```

Then remove the `PATH` entry from your shell configuration file (`~/.bashrc`, `~/.zshrc`, or `~/.config/fish/config.fish`).

### Debian / Ubuntu

```bash
sudo apt remove run
```

### Fedora / RHEL

```bash
sudo dnf remove run
```

### Arch Linux (AUR)

```bash
yay -R run-lang
```

### Snap

```bash
sudo snap remove run-lang
```

### From Source

Remove the installed Run files from the prefix you chose. These include `bin/run`, `bin/run-tools`, `lib/librunrt.a`, `lib/librunxev.a`, `include/run/` and `share/run/stdlib/`.

## Note about Zig

Run's self-hosted compiler translates Run source into C. Building native programs requires Zig 0.16.0 on PATH. The source distribution includes the C snapshot used to start a clean build.

You can install Zig from [ziglang.org/download](https://ziglang.org/download/) or via your system's package manager:

```bash
# macOS
brew install zig

# Arch Linux
pacman -S zig

# Using zigup (cross-platform)
zigup 0.16.0
```
