/* Skip one dispatch on common expression boundaries. Use vmfetch and the
** original opcode bodies, including hooks, coercion, overflow and fallback. */
#define XZ_FINISH_TERM() do { \
  vmfetch(); \
  if (GET_OPCODE(i) == OP_ADD) goto xz_add; \
  if (GET_OPCODE(i) == OP_SUB) goto xz_sub; \
  goto xz_dispatch; \
} while (0)

#define XZ_FINISH_SUM() do { \
  vmfetch(); \
  if (GET_OPCODE(i) == OP_FORLOOP) goto xz_loop; \
  if (GET_OPCODE(i) == OP_CALL) goto xz_call; \
  if (GET_OPCODE(i) == OP_RETURN) goto xz_return; \
  goto xz_dispatch; \
} while (0)
