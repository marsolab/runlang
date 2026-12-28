const std = @import("std");
const Token = @import("token.zig").Token;

/// Index into the nodes array of an Ast.
pub const NodeIndex = u32;
pub const null_node: NodeIndex = 0;

/// Represents a source location range for error reporting.
pub const Span = struct {
    start: u32,
    end: u32,
};

/// Abstract Syntax Tree for the Run language.
pub const Ast = struct {
    source: []const u8,
    /// Borrowed from the loader. Standalone parser users have no file table.
    files: []const @import("source_file.zig").File = &.{},
    package_count: usize = 1,
    package_mode: bool = false,
    import_targets: std.AutoHashMapUnmanaged(NodeIndex, usize) = .empty,
    nodes: std.ArrayList(Node),
    extra_data: std.ArrayList(NodeIndex),
    errors: std.ArrayList(Error),
    allocator: std.mem.Allocator,

    pub const Error = struct {
        tag: ErrorTag,
        loc: Token.Loc,
        expected: ?Token.Tag = null,
        found: ?Token.Tag = null,
    };

    pub const ErrorTag = enum {
        expected_token,
        expected_expression,
        expected_type,
        expected_identifier,
        expected_package_decl,
        expected_main_entrypoint,
        expected_block,
        expected_string_literal,
        invalid_token,
        invalid_alloc_type,
        expected_asm_register,
        expected_arrow_right,
        unexpected_eof,
        unnecessary_semicolon,
        keyword_suggestion,
    };

    pub fn init(allocator: std.mem.Allocator, source: []const u8) Ast {
        var nodes: std.ArrayList(Node) = .empty;
        // Reserve index 0 as null sentinel
        nodes.append(allocator, .{ .tag = .root, .main_token = 0, .data = .{ .lhs = 0, .rhs = 0 } }) catch {};
        return .{
            .source = source,
            .nodes = nodes,
            .extra_data = .empty,
            .errors = .empty,
            .allocator = allocator,
        };
    }

    pub fn deinit(self: *Ast) void {
        self.import_targets.deinit(self.allocator);
        self.nodes.deinit(self.allocator);
        self.extra_data.deinit(self.allocator);
        self.errors.deinit(self.allocator);
    }

    pub fn fileIndex(self: *const Ast, node: NodeIndex) usize {
        var lo: usize = 0;
        var hi = self.files.len;
        while (lo < hi) {
            const mid = lo + (hi - lo) / 2;
            if (self.files[mid].end_node <= node) lo = mid + 1 else hi = mid;
        }
        return lo;
    }

    pub fn addNode(self: *Ast, node: Node) !NodeIndex {
        const index: NodeIndex = @intCast(self.nodes.items.len);
        try self.nodes.append(self.allocator, node);
        return index;
    }

    pub fn addExtra(self: *Ast, data: NodeIndex) !u32 {
        const index: u32 = @intCast(self.extra_data.items.len);
        try self.extra_data.append(self.allocator, data);
        return index;
    }
};

pub const Node = struct {
    tag: Tag,
    main_token: u32,
    data: Data,

    pub const ForIn = struct { first: NodeIndex, second: NodeIndex, iterable: NodeIndex };

    pub fn forIn(self: Node, extra: []const NodeIndex) ForIn {
        std.debug.assert(self.tag == .for_in_stmt);
        const start = self.data.lhs;
        return .{ .first = extra[start], .second = extra[start + 1], .iterable = extra[start + 2] };
    }

    pub const Data = struct {
        lhs: NodeIndex,
        rhs: NodeIndex,
    };

    pub const Tag = enum(u8) {
        // Top-level
        root,

        // Declarations
        /// `fn name(params) ret_type { body }` or `fn (recv Type) name(params) ret_type { body }`
        /// main_token = `fn` keyword
        /// lhs = params start in extra_data, rhs = body block
        /// extra_data layout: [param1, param2, ..., paramN, count, receiver_node, ret_type]
        /// receiver_node = null_node when no receiver
        fn_decl,
        /// `pub fn ...` wraps fn_decl
        /// lhs = inner declaration node
        pub_decl,
        /// `inline fn ...` wraps fn_decl (or pub_decl containing fn_decl)
        /// lhs = inner declaration node
        inline_decl,
        /// File-scope target SDK bindings for a raw runtime unit.
        /// lhs is a block of declarative calls and target guards.
        abi_decl,
        /// `var name type = expr` or `var name type` — mutable variable
        /// lhs = type node (or null_node), rhs = init expr (or null_node)
        var_decl,
        /// `let name type = expr` — immutable variable (compile-time enforced)
        /// lhs = type node (or null_node), rhs = init expr
        let_decl,
        /// `name := expr`
        /// lhs = null_node, rhs = init expr
        short_var_decl,
        /// `Name struct { implements { ... } fields }`
        /// lhs = extra_data start, rhs = field count
        /// extra_data layout: [implements_count, iface1, ..., ifaceN, field1, ..., fieldM]
        struct_decl,
        /// `type Name interface { method_sigs }`
        /// lhs = extra_data start for method sigs, rhs = count
        interface_decl,
        /// Bare method signature in an interface: `name(params) ret_type`
        /// main_token = method name, lhs = params start, rhs = null_node
        /// extra_data: [ret_type]
        method_sig,
        /// `type Name = variants`
        /// lhs = extra_data start for variants, rhs = variant count
        type_alias,
        /// `type Name Type` or `type Name Type { implements(...) }`
        /// main_token = kw_type, lhs = type node, rhs = extra_data start + 1 (or null_node)
        /// extra_data layout (when rhs != null_node): [implements_count, iface1, ..., ifaceN]
        /// Note: rhs is biased by +1 to avoid ambiguity with null_node (0). Decode: extra_start = rhs - 1.
        type_decl,
        /// `package name`
        /// main_token points to the package name identifier
        package_decl,
        /// `use "path"`
        /// main_token points to the string literal
        import_decl,

        // Struct internals
        /// A single struct field: `name: type`
        /// lhs = type node, rhs = default value (or null_node)
        field_decl,

        // Function parts
        /// A function parameter: `name: type`
        /// lhs = type node
        param,
        /// A variadic function parameter: `name ...type`
        /// main_token = param name identifier
        /// lhs = element type node
        variadic_param,
        /// A method receiver: `(self &Type)`, `(self: @Type)`, or `(self Type)` (Go-style)
        /// main_token = receiver name identifier
        /// lhs = type node (type_ptr for &T, type_const_ptr for @T, type_name for value receiver)
        receiver,

        // Statements
        /// `return expr`
        /// lhs = expr (or null_node for bare return)
        return_stmt,
        /// `defer expr`
        /// lhs = expr
        defer_stmt,
        /// `break`
        break_stmt,
        /// `continue`
        continue_stmt,
        /// `run expr`
        /// lhs = function call expr
        run_stmt,
        /// Expression used as statement
        /// lhs = expr
        expr_stmt,
        /// `{ stmts }`
        /// lhs = extra_data start, rhs = statement count
        block,
        /// `if cond { then } else { otherwise }`
        /// lhs = condition, rhs = extra_data start
        /// extra_data layout: [then_block, else_node]
        if_stmt,
        /// `if cond :: then_expr else else_expr` (ternary)
        /// lhs = condition, rhs = extra_data start
        /// extra_data layout: [then_expr, else_expr]
        if_expr,
        /// `for cond { body }` or `for { body }`: lhs = condition, rhs = body
        for_stmt,
        /// lhs = extra_data [first binding, optional second binding, iterable], rhs = body
        for_in_stmt,
        /// `switch expr { arms }`
        /// lhs = expr, rhs = extra_data start for arms
        switch_stmt,
        /// A single switch arm: `pattern :: expr`
        /// lhs = pattern, rhs = body
        switch_arm,
        /// Assignment: `lhs = rhs`
        assign,
        /// Channel send: `ch <- val`
        /// lhs = channel expr, rhs = value expr
        chan_send,

        // Expressions
        /// Integer literal
        int_literal,
        /// Character literal. lhs holds the decoded Unicode scalar value.
        char_literal,
        /// Float literal
        float_literal,
        /// String literal
        string_literal,
        /// Bool literal (true/false)
        bool_literal,
        /// `null`
        null_literal,
        /// Identifier reference
        ident,
        /// `a + b`, `a - b`, etc.
        /// lhs = left operand, rhs = right operand
        binary_op,
        /// `-a`, `!a`, `not a`
        /// lhs = operand
        unary_op,
        /// `func(args)`
        /// lhs = callee, rhs = extra_data start for args
        call,
        /// Struct literal: `Type{ field: val, ... }` or `Type{ .field = val, ... }`
        /// lhs = type name node, rhs = extra_data start for field inits
        struct_literal,
        /// SIMD literal: `v4f32{ 1.0, 2.0, 3.0, 4.0 }`
        /// lhs = type name node, rhs = extra_data start for lane expressions
        simd_literal,
        /// Array/slice literal: `[a, b]` or `[32]byte{1, 2}`
        /// lhs = explicit type node (or null_node), rhs = extra_data start for elements
        array_literal,
        /// Tuple literal: `(a, b, c)`
        /// lhs = null_node, rhs = extra_data start for elements
        tuple_literal,
        /// A struct literal field init: `name: expr` or `name = expr`
        /// lhs = value expr
        struct_field_init,
        /// `obj.field`
        /// lhs = object expr
        field_access,
        /// `arr[index]`
        /// lhs = array expr, rhs = index expr
        index_access,
        /// `&expr` (address-of, read/write pointer)
        addr_of,
        /// `@expr` (address-of, read-only pointer)
        addr_of_const,
        /// `expr.*` or `*expr` (dereference)
        deref,
        /// `try expr` or `try expr :: "context"`
        /// lhs = operand, rhs = context string expr (or null_node)
        try_expr,
        /// Range expression: `a..b`
        /// lhs = start, rhs = end
        range,
        /// `<-ch` (channel receive)
        /// lhs = channel expr
        chan_recv,
        /// Anonymous function / closure
        /// lhs = params (extra_data range), rhs = body
        closure,
        /// `.variant` or `.variant(data)` — sum type variant
        /// lhs = data expr (or null_node)
        variant,
        /// `alloc(type[, capacity][, allocator: expr])`
        /// lhs = allocated type node, rhs = extra_data start
        /// extra_data layout: [capacity_expr_or_null, allocator_expr_or_null]
        alloc_expr,

        // Types (used in type position)
        /// Simple named type: `int`, `string`, `MyStruct`
        type_name,
        /// Pointer type: `&T`
        type_ptr,
        /// Const pointer type: `@T`
        type_const_ptr,
        /// Nullable type: `T?`
        type_nullable,
        /// Error union type: `!T`
        type_error_union,
        /// Slice type: `[]T`
        type_slice,
        /// Channel type: `chan T`
        type_chan,
        /// Map type: `map[K]V`
        type_map,
        /// Array type: `[N]T`
        type_array,
        /// Function type: `fun(params) ret_type`
        /// lhs = params start in extra_data, rhs = return type node
        /// extra_data layout: [param1, param2, ..., paramN, count]
        type_fn,
        /// Tuple type: `(A, B, C)`
        /// lhs = extra_data start for element types, rhs = element count
        type_tuple,
        /// Anonymous struct type: `struct { field1 type1, field2 type2 }`
        /// lhs = extra_data start for field_decl nodes, rhs = field count
        type_anon_struct,

        // Anonymous struct literal
        /// `.{ field1: val1, field2: val2 }`
        /// lhs = null_node, rhs = extra_data start for field inits
        anon_struct_literal,

        // Assembly
        /// `asm(inputs; clobber: regs) ret_type { body }`
        /// main_token = kw_asm
        /// lhs = extra_data start, rhs = body block node
        /// extra_data layout: [input_count, input1, ..., inputN, clobber_count, clobber1, ..., clobberM, ret_type_node]
        asm_expr,
        /// Input binding: `expr -> register`
        /// main_token = register identifier token
        /// lhs = expression node, rhs = null_node
        asm_input,
        /// Assembly body block containing raw assembly text and optional platform conditionals
        /// main_token = l_brace token
        /// lhs = extra_data start for body items, rhs = body item count
        /// Body items are either asm_simple_body or asm_platform nodes
        asm_body,
        /// Raw assembly text span (non-platform-conditional instructions)
        /// main_token = first token of text span
        /// lhs = source start offset, rhs = source end offset
        asm_simple_body,
        /// Platform-conditional section: `#x86_64 { ... }`
        /// main_token = hash token
        /// lhs = source start offset (of body text), rhs = source end offset
        /// The platform name is the identifier token at main_token + 1
        asm_platform,
    };
};
