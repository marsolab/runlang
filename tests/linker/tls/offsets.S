// Fields that ordinary optimized C rarely emits.
#ifdef __x86_64__
.data
.quad initialized@TPOFF+3
.quad zero@DTPOFF+12
#else
.text
movz x9, #:tprel_g2:zero
movk x9, #:tprel_g1_nc:zero
movk x9, #:tprel_g0_nc:zero
ldr w9, [x10, #:tprel_lo12_nc:zero+12]
#endif
