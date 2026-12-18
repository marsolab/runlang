// TextMate patterns for fenced Run samples in the language reference.
export default {
  name: "run",
  scopeName: "source.run",
  patterns: [
    { name: "comment.line.double-slash.run", match: "//.*$" },
    { name: "comment.block.run", begin: "/\\*", end: "\\*/" },
    {
      name: "string.quoted.double.run",
      begin: '"',
      end: '"',
      patterns: [{ name: "constant.character.escape.run", match: "\\\\." }],
    },
    {
      name: "keyword.control.run",
      match:
        "\\b(package|use|pub|fun|type|struct|interface|const|var|if|else|for|in|switch|return|break|continue|defer|try|run|unsafe|and|or|not)\\b",
    },
    {
      name: "storage.type.run",
      match: "\\b(chan|bool|string|byte|int|uint|[iu](8|16|32|64)|f32|f64|map)\\b",
    },
    { name: "constant.language.run", match: "\\b(true|false|null)\\b" },
    { name: "constant.numeric.run", match: "\\b[0-9]+\\b" },
    { name: "entity.name.function.run", match: "\\b[a-zA-Z_][a-zA-Z_0-9]*(?=\\()" },
  ],
};
