Name:           run
Version:        %{_run_rpm_version}
Release:        1%{?dist}
Summary:        Systems programming language compiler with Go simplicity and low-level control

License:        MIT
URL:            https://runlang.dev
Source0:        https://github.com/marsolab/runlang/releases/download/v%{_run_version}/run-%{_run_version}-linux-%{_run_arch}.tar.gz

Requires:       zig >= 0.16

# Disable debug package generation — we ship a pre-built binary.
%global debug_package %{nil}

# Disable binary stripping — the binary is already stripped at build time.
%define __strip /bin/true

%description
Run is a systems programming language that combines the simplicity and
readability of Go with fine-grained control over memory and hardware.
It features generational references for memory safety without a garbage
collector or borrow checker, green threads for concurrency, and compiles
to native code via C.

The compiler requires Zig (>= 0.16) as it uses 'zig cc' for C compilation
and linking.

%prep
%setup -q -n run-%{_run_version}-linux-%{_run_arch}

%install
rm -rf %{buildroot}

sh ./install.sh "%{buildroot}/usr/local"

%files
%license LICENSE
/usr/local/bin/run
/usr/local/bin/run-tools
/usr/local/lib/librunrt.a
/usr/local/lib/librunxev.a
/usr/local/include/run/
/usr/local/share/run/

%changelog
