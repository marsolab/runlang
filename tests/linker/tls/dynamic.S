.data
.type initialized,%tls_object
#ifdef __x86_64__
.reloc 0, R_X86_64_DTPMOD64, initialized
.reloc 8, R_X86_64_DTPOFF64, initialized
.reloc 16, R_X86_64_TPOFF64, initialized
.reloc 24, R_X86_64_TLSDESC, initialized
#else
.reloc 0, R_AARCH64_TLS_DTPMOD64, initialized
.reloc 8, R_AARCH64_TLS_DTPREL64, initialized
.reloc 16, R_AARCH64_TLS_TPREL64, initialized
.reloc 24, R_AARCH64_TLSDESC, initialized
#endif
.zero 40
