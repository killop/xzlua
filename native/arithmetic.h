/* Skip one dispatch on common expression boundaries. Use vmfetch and the
** original opcode bodies, including hooks, coercion, overflow and fallback.
** Under computed-goto (Clang/GCC), vmbreak already emits an independent
** per-opcode indirect branch with its own BTB slot; routing through a shared
** xz_dispatch label would alias BTB entries across opcodes. */
#if defined(ZLUA_USE_COMPUTED_GOTO) && ZLUA_USE_COMPUTED_GOTO
#define XZ_FINISH_TERM() vmbreak
#define XZ_FINISH_SUM() vmbreak
#else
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
#endif
