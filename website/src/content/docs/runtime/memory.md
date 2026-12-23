---
title: "Runtime Memory and Ownership"
sidebar:
  order: 3
---

## Allocation and generations

A generational reference identifies an allocation by both address and
generation. Its owner is responsible for releasing the allocation. Other
references can borrow it. Reusing a slot for a different object must not
make an old reference valid again.

`system/alloc.run` keeps a header immediately before the payload. The
header stores the generation, requested size, capacity, pool slot and an
optional element visitor.

1. Allocation rounds up the requested alignment, checks overflow and
   finds a reusable block that meets the alignment and capacity requirements.
   A new block comes from the host allocator.
2. Each lifetime gets a fresh generation. The allocator clears the requested
   range. Slice relocation can supply a live prefix directly and clear only
   the remaining bytes.
3. A checked dereference compares the stored generation against the live
   header. A mismatch or a freed generation reports an invalid access.
4. Freeing a block runs its visitor, invalidates its generation and makes
   it available for reuse. Its header remains readable.

There are 17 power-of-two classes from 16 bytes to 1 MiB. Larger blocks
use a first-fit list. Recent frees use an atomic exchange slot. Additional
blocks spill to a shared free list. Contention activates separate slots
for the small classes. Storage retained in these pools can keep the
process's resident memory above the current live byte count.

`runtime.memStats()` exposes allocation, free, byte and generation-check
counts. Counters are advisory during concurrent updates. The
`runtime.gcDisable()` and `runtime.gcEnable()` functions control generation
checks. Ownership and destructor calls continue in either mode.

## Ownership transfer

A borrowed reference can be returned to its owner. Transfer requires a
matching root address and generation. A successful transfer removes
ownership from the donor before cleanup. The same rule applies to slice
views, including views into the middle of an allocation.

Visitors walk the owning fields of nested values. They allow the runtime
to find a value that must survive a return and to drop the other fields
when a scope exits. A reference to a stack slot has a separate
representation. The stack slot must stay live for the duration of the borrow.

## Strings

Strings have byte length and can contain embedded NUL bytes. The C ABI
uses a descriptor. The native ABI represents the empty string with zero
and stores a reference count, length and immutable payload together for
other strings. Concatenation checks the total length before allocation.
Converting between a string and a byte slice copies its contents.

On 64-bit targets with static string support, the compiler stores literal
bytes in read-only object data. A zero reference count identifies that
storage. Copies of a literal can cross a function boundary without allocating
a buffer. A call with even one computed return still uses the ordinary
ownership protocol. A local that can be reassigned or borrowed by address
keeps its cleanup so a later owned value is released on scope exit.

String indices and ranges use byte offsets. A UTF-8 decoder result packs
the scalar and byte width into one word. A malformed sequence yields U+FFFD
and consumes one byte. A valid encoding of U+FFFD consumes three bytes.

## Slices

An append that needs space starts with capacity four or doubles the current
capacity. Before reserving storage it checks the target byte limit and
whether the slice can grow. An input element may point into the old buffer.
The runtime copies it and the visible range before retiring that buffer.

For elements with destructors, relocation clears only the transferred slots.
An owner of a subrange can then drop the excluded prefix and suffix exactly
once. A borrowed or read-only view retains its restrictions.

Copying between slices transfers at most the shorter length and leaves
both lengths unchanged. Plain elements use an overlapping move. Managed
elements need an additional step. The runtime stages incoming values
before dropping overwritten owners, since nested slices can share storage
even when the outer ranges appear disjoint.

## Maps

The hash table uses Robin Hood probing. Each bucket contains a hash and a
one-based entry index. Zero denotes an empty bucket. Key and value storage
is separate, so displacing a bucket moves only its metadata. A deleted slot
can be reused. On growth the runtime can redistribute the stored hashes
without calling the key hash function again. Typed key handling and
ownership visitors cover string keys and nested values.

## Raw byte operations

| Operation | Contract |
| --- | --- |
| `memcpy` | Copy disjoint byte ranges and return the destination. |
| `memmove` | Copy ranges that may overlap, preserving the original source bytes. Return the destination. |
| `memset` | Fill with the low eight bits of the value and return the destination. |
| `memcmp` | Return the difference of the first unequal unsigned bytes, or zero for equal ranges. |

The public C names have a `run_` prefix. A zero count allows null addresses.
The Run API treats nonpositive counts as empty. Raw addresses do not keep
owners alive. An address borrowed through `unsafe.sliceData` must be
reacquired after the slice relocates. See the
[unsafe memory package](/stdlib/packages/#raw-memory-operations) for examples.

Virtual address reservations, page protection and stack mappings are
described in [Platform](/runtime/platform/).
