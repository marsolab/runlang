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

A source checkout needs a host C compiler once. On macOS or Linux, use Python 3 to verify the checked-in snapshot and build the initial compiler.

```bash
git clone https://github.com/marsolab/runlang.git
cd runlang
python3 bootstrap/native.py --prefix run-out
./run-out/bin/run run examples/hello
```

The [direct bootstrap instructions](/reference/self-hosting-plan/) show the same steps using only the shell and a C compiler. The resulting Run compiler builds the runtime and applications itself. From the repository root, use `./run-out/bin/run install --prefix ~/.local .` to create another installation. The final `.` selects the current checkout.

Alternatively, run `zig build` with Zig 0.16.0 from the repository root to install the native compiler under `zig-out/`. Keep `bin/run` and `share/run` together when moving an installation. Both `--sdk` and `--runtime-only` use the C headers in `stage0/runtime/`.

### Upgrading from alpha 1

The `v0.1.0-alpha.1` installer expects the old `stage1/` and `stdlib/` directories. Use the Python bootstrap above to upgrade from that release. A compiler built from `ba011be` can run `run install --prefix next .` directly.

You can also upgrade using only the installed alpha release. Keep its `bin/run` and `share/run/` together and run these commands from the repository root. The first build uses the installed standard library. The new compiler then copies `src/library/` to `run-out/share/run/stdlib/`.

```bash
mkdir -p run-out
run build -o run-out/run-next src/compiler
./run-out/run-next install --prefix run-out .
./run-out/bin/run run examples/hello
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

Remove the Run files under your chosen prefix. A source installation contains `bin/run` and `share/run/`. The bootstrap wrapper also keeps `bin/run-seed`. If you installed an SDK, remove only the corresponding Run libraries and `include/run/` headers.

## Toolchain requirements

Running the installed compiler requires the system ABI for the target host. Zig 0.16.0 is used for optional development workflows such as regression comparisons. A normal application build can run with an empty `PATH`.
