# Design note: capturing closures

Status: **decided (2026-12-23)**. §0 records the decision and the
implementation. §1–§8 are the original analysis that led to it.
Source paths below are relative to the [repository root](../../).

## 0. Decision (ADR)

**Context.** [The specification](../../SPEC.md) promises "full closures" without defining capture
semantics. The memory model forbids GC and reference counting.

**Decision (project owner, 2026-12-23).**

- **Q1 = A: capture by reference (Go-like).** `var x = 0; inc := fun() { x = x + 1 }; inc(); println(x)`
  prints `1`. A captured variable lives in a heap cell. Each cell has exactly
  one owner. Every other holder has a generational borrow. When the owner is
  gone, a borrow traps deterministically with a clear runtime message. The
  checker rejects what it can prove invalid. An escaping closure (returned,
  stored in a record/map/slice/global, passed out) takes ownership of the
  cells it captures. The frame keeps only a borrow ("move on escape").
- **Q2 = R2: one-word function value pointing to a closure object
  `{code, captures...}`.** Named functions and non-capturing closures do not
  allocate per use. Indirect calls pass the closure object as a hidden first
  argument. These are unchanged: C function-pointer types under
  `--unsafe-c-abi`, exported callbacks, the runtime, SDK headers and interface
  method tables. Passing a capturing closure where a C function pointer is
  expected is a precise diagnostic.
- **Q3 = yes.** A closure under `run` captures only task-copy-safe types
  (no slices, maps, references or function values). Function values stay
  non-sendable on channels. A `run` closure copies its captures. The checker
  therefore rejects a `run` closure that captures a variable assigned after
  the capture, whether by the closure itself or by the enclosing scope. The
  copy is then indistinguishable from by-reference semantics.

**Consequences / implementation mapping** (details in §9):

- A captured local becomes an *owned reference cell* in the declaring frame.
  This reuses the runtime's existing owned/root-alias/borrowed reference
  states through `run_native_ref_alloc` in the compiler and
  `src/runtime/system/ownership.run` in the runtime. A closure object holds root-alias copies of its
  cells. The runtime's existing "claim" pass already runs when a value is
  returned (`run_native_value_escape`) or stored into a longer-lived place
  (`run_native_value_store`, `run_native_object_put`, slice and map stores).
  It transfers ownership of a cell from the frame to the escaping closure
  object (`runGenRefTake`). This gives "move on escape" without new
  ownership machinery.
- Static closure objects need data with code relocations. The native object
  writers (Mach-O, ELF, PE, Wasm) do not support that today. Named functions
  and non-capturing closures instead use an *immortal* closure object that
  the runtime interns on first use (`run_native_object_function`). It is
  allocated once per function for the life of the process, never per use,
  and is outside the generational allocator, so allocation-balance probes do
  not count it. This is the one deviation from "static objects" in Q2. It is
  invisible to programs.

## 1. What exists today

- `SPEC.md` (Functions) says only: "Full closures supported:
  `fun(x int) int { return x + 1 }`" and (Concurrency) `run fun() { do_work() }`.
  It does not say how captured variables behave.
- The tour page [on closures](../../website/src/content/docs/tour/23-closures.md) shows a
  `make_counter` example in which the closure assigns a captured `var count`
  and the state persists across calls, with "each call to `make_counter`
  creates a new independent counter". This example is satisfied by both
  by-reference and by-value-with-mutable-copy semantics (§3), so it does not
  settle the question.
- [The compiler reference](../../website/src/content/docs/reference/compiler-status.md) states that closures
  that capture local variables are unsupported.
- The compiler rejects every capture with "closures that capture outer
  variables are unsupported": `src/compiler/check_expr.run:150`,
  `src/compiler/check_call.run:12`, `src/compiler/target_c_call.run:117`,
  `src/compiler/target_c_methods.run:114`. Capture detection is `hiddenCapture` /
  `recordClosureScope` in `src/compiler/target_c_functions.run`.
- A closure literal is lowered as a top-level function (`run_closure_<id>` in
  IR, `closure_<id>` in C) and its value is a bare code address:
  IR `closure_create` (`src/compiler/ir_expr.run:236,326`), native
  `nativeFunctionValue` (`src/compiler/native_calls.run:11`), C `(stage1_fn)closure_<id>`
  (`src/compiler/target_c_functions.run:134`), WebAssembly a table index.
- Function values are one machine word (one `i32` on wasm). They can be stored
  in locals, records, slices and maps and called indirectly
  (`nativeIndirect`, `callValue`).
- Function values, slices, maps and references are **not** task-copy safe
  (`taskCopySafe`, `src/compiler/target_c_channel.run:14`): they cannot be spawn
  arguments or cross tasks. `run fun() { ... }` spawns a non-capturing closure.
- Ownership: slices, maps, strings and records with managed leaves have unique
  backing storage. Assigning a managed value from a place *borrows* it
  (generation-checked); returning or storing a temporary *moves* it
  (`src/compiler/ir_owner.run`). Owners are released deterministically at scope
  exit (`owner_unwind`). There is no reference counting and no GC.

## 2. Constraints from SPEC

1. No GC and no reference counting (Memory Model). A shared, mutable
   environment cell therefore needs exactly one owner; other holders must be
   generational borrows.
2. Deterministic destruction: an environment must be freed at a statically
   known point (when its single owning function value is released).
3. Go-like defaults for pointers (`&T`), read-only `@T`.
4. Green threads may run on several OS threads; anything reachable from two
   tasks must be task-copy safe.

## 3. Capture mode — the open, user-observable choice

The observable difference is in programs like:

```run
var x = 0
inc := fun() { x = x + 1 }
inc()
fmt.println(x)        // A: 1     B: 0
x = 10
inc()                 // A: closure sees 10 → 11    B: closure's copy 1 → 2
```

### Option A — by reference (Go, Swift, JS)

Captured variables become cells in a heap environment shared by the enclosing
frame and all closures created from it. Mutation is visible both ways.

- Familiar to Go users; matches "Go-like semantics" in the pointer section.
- Ownership problem: the cell must outlive both the frame and every closure,
  but SPEC forbids RC/GC. With a single owner, either (a) the frame owns the
  environment and an escaping closure (`make_counter`) traps on call after the
  frame returns — unless returning the closure transfers ownership, which then
  makes later frame accesses to `x` generation-checked and potentially
  trapping (e.g. after the closure value stored in a record is destroyed); or
  (b) the closure owns it, with the same frame-side trap. Two closures
  capturing the same variable need one owner and one borrow, so destroying the
  owner invalidates the other closure. Every access to a captured local
  becomes an indirect, generation-checked access.
- `run` with a by-reference capture is a data race across OS threads; it would
  have to be rejected or forced to copy, so semantics would differ between
  `run fun() {...}` and an ordinary call.

### Option B — by value, closure-owned mutable copy (C++ `[=] mutable`, Rust `move`)

At creation, each captured variable is copied into the closure's environment
exactly as `let c = x` would copy it (scalars copied; managed values borrowed
or moved by the existing assignment rules). The closure body may assign its
copy; that state persists across calls of that closure value. The enclosing
variable is unaffected.

- `make_counter` works. The program above prints `0` / `2`.
- Fits the memory model: the environment has exactly one owner (the function
  value), freed deterministically when that value is released; copying a
  function value borrows the environment like a slice header (generation
  checked), moving it (return, store of a temporary) transfers ownership.
- `run fun() {...}` is natural: the environment is moved into the task; the
  captured types must be task-copy safe (same rule as spawn arguments).
- Footgun for Go users: assignments inside the closure are invisible to the
  enclosing scope and vice versa.

### Option C — by value plus "capture = move" restrictions (recommended)

Implement B, but reject the programs in which A and B would differ, so every
accepted program behaves the same under both models:

1. A `var` assigned inside a closure is *moved* into that closure: using it in
   the enclosing function after the closure expression is a
   "use of captured variable after it moved into a closure" error, and it may
   be captured by only one closure.
2. A captured variable may not be assigned in the enclosing function after
   the closure expression ("captured variable modified after capture").
3. `let`, parameters and variables that are never reassigned after capture are
   unrestricted (A and B agree).

This gives deterministic, single-owner environments now, keeps the tour
example valid, never silently surprises Go users, and leaves room to relax to
A later without changing the meaning of any accepted program. Loop variables:
each closure captures the value of the current iteration (Go 1.22 semantics),
identical under A and B.

**Decision needed:** A, B or C. The rest of this note assumes C (or B).

## 4. Managed values, references and lifetimes (under B/C)

| Captured local type | Capture behaviour | Diagnostics |
|---|---|---|
| scalars, enums, plain records | copied | none |
| `string` | copied as the existing assignment does (literal/immortal or owned copy) | none |
| slice / map / record with managed leaves, **temporary or last use** | moved into the environment | use after move (existing move rules) |
| slice / map / managed record **still used afterwards** | borrowed (generation-checked), as `let c = s` does today | if the closure escapes (returned, stored into a longer-lived place, or spawned) while borrowing a local owner: "closure escapes with a borrowed reference to local 's'" |
| `&T` / `@T` locals | the reference is copied (it is already a generational borrow); `@T` stays read-only inside the closure | escaping is allowed: misuse traps at the generation check, as for any stored reference |
| receiver / parameters | as their declared type above | same |
| function values | copied as a borrow of the inner closure's environment, or moved when the inner closure is a temporary (nested closures) | escaping with a borrowed environment is diagnosed like slices |

An escaping closure is one that is returned, stored into a field, element, map
value, global or outer variable, passed as a `run` target, or sent on a
channel. The check is conservative and local (no inter-procedural analysis).
Passing a closure as an argument is not escaping (the callee only borrows it).

## 5. Environment allocation and destruction

- A non-capturing closure and a named function have no environment (null
  environment pointer, no allocation) — existing code keeps its cost.
- A capturing closure allocates one environment record per evaluation of the
  closure expression through the runtime allocator (a generational
  allocation, so borrows of it are checked). Layout: a header word holding
  the environment's destroy function, then the captured values in declaration
  order with their natural layout.
- The function value that receives the result of `closure_create` is the
  owner. It is released by the existing owner machinery: scope unwind, field
  or element overwrite (`owner_replace`), map value replacement, record/slice
  destruction. Release calls the environment's destroy function (which
  releases moved-in managed captures, newest first) then frees it.
- Function types therefore become "managed" for `ownerHasUniqueStorage`, which
  is what makes records/slices/maps holding closures release them.

## 6. Function-value representation and ABI

A capturing closure needs an environment pointer at the call site. Options:

- **R1 — two words `{code, env}`.** Indirect calls pass `env` as a hidden first
  argument. Named functions used as values need a thunk (or a convention
  where the hidden argument is ignored). Doubles the size of every function
  value in records, slices and maps; changes record layouts that contain
  function values.
- **R2 — one word pointing at a closure object `{code, captured...}`**
  (recommended). Named functions and non-capturing closures get one static,
  immortal closure object in read-only data whose `code` is a thunk without
  the hidden argument, or the function itself when the backend passes the
  closure pointer in a register the callee ignores. Indirect call:
  load `code` from `[f]`, call `code(f, args...)`. Size of a function value is
  unchanged (one word; one `i32` linear-memory address on wasm, with the
  `code` slot holding the table index for `call_indirect`). Environment
  allocation and the function value's ownership coincide.

Either way the meaning of a Run function value changes from "code address" to
"closure object", which affects:

- **Native backend (x86-64, AArch64; Mach-O/ELF/PE):** `nativeFunctionValue`
  produces the static closure object's address for named functions;
  `nativeIndirect` loads the code pointer and passes the closure as the first
  integer argument. Direct calls of named functions are unchanged.
- **WebAssembly:** function values become linear-memory addresses of closure
  objects; `call_indirect` uses the loaded table index with the closure
  pointer as an extra first `i32` parameter (type section gains the extended
  signatures). Wasm task switching (`machine_wasm_tasks.run`) must treat the
  extra argument like any other.
- **Interfaces:** dispatch loads raw code addresses from static method tables
  (`src/compiler/native_interfaces.run`), not Run function values, so
  interfaces are unaffected.
- **`--unsafe-c-abi` / C ABI types** (`abiImported`, `C…` function typedefs)
  and exported callbacks: these must stay raw C code pointers. Only a named
  function or a non-capturing closure converts to such a type; converting a
  capturing closure gets the diagnostic "closure that captures 'x' cannot be
  passed as a C function pointer". The runtime (built with `--unsafe-c-abi`)
  and the SDK headers keep their current ABI.
- **Explicit C export path (`target_c_*`):** either lowers the same closure
  objects (`struct { stage1_fn code; ... }`) or keeps rejecting captures with
  the precise diagnostic "closures that capture outer variables are not
  supported by the C export path". Recommended: implement it, since the
  seed/bootstrap C exports go through this path and the compiler itself may
  start using closures.
- **Seed and bootstrap:** the seed compiler (`bootstrap/run.c`) must compile
  the new compiler sources. As long as the compiler sources do not use
  capturing closures, generation 1 is unaffected; the representation change
  is visible only in generations 2/3, which must stay byte-identical.

**Decision needed:** whether changing the in-memory representation of function
values (R2, or R1) is acceptable. It is an internal ABI change for Run
function values, not for the C ABI.

## 7. Green threads and channels

- `run fun() { ... }` with captures: the environment is moved into the task;
  every captured type must be task-copy safe (no slices, maps, references or
  function values — same rule as spawn arguments). Diagnostic:
  "closure passed to run captures 'x' of type []int, which cannot cross tasks".
  Capturing a `var` in a `run` closure follows §3 rule 1 (it moves).
- Function values remain non-task-copy-safe, so closures cannot be sent on
  channels or passed as spawn arguments. Relaxing that would need a "sendable
  closure" notion and is out of scope.

## 8. Implementation outline (after the decision)

1. Checker: replace the capture rejections with capture collection per closure
   (name → binding, mutated?, used-after?), the §3/§4/§7 diagnostics, and mark
   function types managed.
2. IR: `closure_create` takes the captured values; `env_load`/`env_store` for
   captured variables inside the body; indirect calls pass the closure.
3. Native and wasm lowering per §6; owner release hooks per §5.
4. C export path per §6.
5. Tests: e2e/native corpus programs for counters, captured
   strings/records/slices, nested closures, closures in records and maps,
   passed/returned, under `run`, plus negative diagnostics; allocation balance
   via the runtime's checks.
6. Docs: compiler-status, tour page 23 (also fix its `x: int` parameter
   spelling to SPEC's `x int`).

## 9. Implementation (as built)

### 9.1 Checker (`src/compiler/closures.run`)

- An identifier that names a local of an enclosing function is recorded as a
  capture of every closure between its use and its declaration, so a nested
  closure's captures also become captures of the closures around it. The
  declaration is marked *captured*. Writability, moved-value and read-only
  rules are those of the original local. Example: assigning to a captured `x := 0`
  reports `cannot assign to immutable variable 'x'`.
- `--unsafe-c-abi` (runtime and adapter code) rejects captures:
  `closures that capture variables are not supported with --unsafe-c-abi`.
- A closure under `run` reports
  `closure passed to run captures 'x' of type T, which cannot cross tasks`
  for slices, maps, references and function values. It reports
  `closure passed to run captures 'x', which is assigned after the capture (run closures copy their captures)`
  when the captured variable is assigned (`=`, compound assignment, `&x`
  or a mutating method call):
  - inside any closure, or
  - after the `run` statement in the same function, or
  - anywhere when the variable belongs to an enclosing closure's frame, or
  - inside a loop that also contains the `run` statement but not the
    declaration.

### 9.2 Representation and calls (`src/compiler/native_closures.run`)

- A function value is one word, a kind-3 object `{code, capture refs...}`.
  `code` takes the object as a hidden first argument. Each capture field is a
  root-alias reference (kind 4) to the variable's cell.
- A named function becomes a value through `run_local_thunk_<id>`, which
  ignores the hidden argument and calls the function. Its object, and the
  object of a closure without captures, is interned once per code address by
  `run_native_object_function` (immortal, outside the generational
  allocator). Copies, stores and drops treat an immortal object as shared, so
  it never moves and is never freed.
- A call through a function value loads `code` from field 0 and performs an
  indirect call with the object prepended to the arguments. Interface
  method tables still contain raw function addresses.
- On the public ABI of an exported function, a C function pointer arrives
  as a negative word and is called directly (or through the generated
  adapter). A Run value leaving through a C function-pointer parameter or
  result is converted by `runNativeObjectForeign`:
  - an immortal object yields its raw address;
  - a capturing closure fails with
    `a closure that captures variables cannot be passed as a C function pointer`;
  - any other Run function value fails with
    `this Run function cannot be passed as a C function pointer`.
- `run ir` resolves a captured name to the enclosing function's slot, which
  matches by-reference semantics. The closure lists those slots as
  `capture <slot> <type> <name>` lines in its header. Slots visible where a
  closure is created are not constant-folded afterwards. When a program has
  captures, `run ir` also runs the checker.
- The C export path (`--emit-c`, `--emit-c-only`) rejects capturing closures
  with `closures that capture variables are not supported by the C export
  path (captured 'x')`. Freestanding objects reject every function value
  (`function values require the runtime`).

### 9.3 Cells, ownership and escape

- A captured local (or parameter) lives in an owned reference cell
  (`run_native_ref_alloc`) rooted in the declaring frame at the declaration's
  depth. A captured loop variable gets a fresh cell per iteration (depth + 1),
  so closures created in different iterations see different variables.
- Inside the closure body, captured variables are reached through the
  environment's references. These are read with `run_native_ref_capture_get` or
  `run_native_ref_capture_load`, written with `run_native_ref_capture_set`, and
  borrowed for `&x` or method receivers with `run_native_ref_capture_borrow`.
  Every access first checks that the cell's generation is still live.
- A closure object is a normal managed object, so the existing claim pass
  applies. Returning it (`run_native_value_escape`) or storing it into a
  place outlived by the frame transfers each cell from the frame's root to
  the object (`runGenRefTake`). That place can be a global or a record,
  slice or map at a shallower depth. The frame keeps a borrow. Later
  claims see that the frame no longer owns the cell and leave it with its
  first owner.
- Reading a captured *function value* copies the object reference (one
  word plus a root-alias reference per capture); it does not copy the cells.

### 9.4 Programs that trap

Every trap below aborts with
`run: captured variable used after the closure or frame that owned it was destroyed`
(exit 134/SIGABRT on POSIX, exit 3 on Windows). Each is covered by an
executable fixture.

1. **The owning closure is destroyed while another holder still uses the
   cell** (`closure_capture_trap_owner.run`). Two closures capture `n`. Storing
   the first in a global moves the cell into it. The second closure, which is
   returned, holds a borrow. Replacing the global frees the cell, and the
   next call of the second closure traps.
2. **The declaring frame outlives the owner it gave the cell to**
   (`closure_capture_trap_frame.run`). `main` stores a closure capturing `n` in a
   global, which takes the cell. `main` keeps a borrow. After the global is
   replaced, reading `n` in `main` traps.
3. **A callee, not the declaring frame, stores the closure in a longer-lived
   place** (`closure_capture_trap_callee.run`). A store claims cells only
   from the roots of the frame that performs it. When `keep(f)` stores `f`
   in a global, `setup`'s frame still owns the cell, the global holds a
   borrow, and the cell is freed when `setup` returns. Calling the global
   afterwards traps. To keep such a closure alive, return it (or store it)
   from the function that declares the captured variable.

Programs not covered by these three cases do not trap. These include:

- calling, returning or passing down a closure;
- storing it into locals, records, slices or maps of the declaring function
  and returning those;
- re-capturing in nested closures;
- `run` closures, which copy their captures.

The allocation-balance fixture (`closure_capture_balance.run`) checks that these
paths free every cell and object.
