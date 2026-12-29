# Reference encoder and linkers

These Zig sources implement the comparison tool used by the compiler, linker
and assembly regression suites. From the repository root, build this installation with
`zig build comparison-sdk`. It has its own `zig-out/comparison` prefix.
A regular installation uses the Run implementations in `src/compiler/`.

For this test package, `build.zig` replaces `src/compiler/native_driver.run` with
the file of the same name in this directory. Only that driver can compile a
translation with Zig or invoke `run-tools`. The production compiler can export
a C file on request. It cannot switch drivers by installing a different SDK.

Keep the reference tool independent of the native encoder. C clients,
external linkers and these writers exercise the public object and system
ABIs from outside the implementation under test.
