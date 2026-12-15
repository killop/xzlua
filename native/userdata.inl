static void zlua_attach_ud_metatable (lua_State *L, Udata *u, int mtRef) {
  const TValue *mtv = luaH_getint(hvalue(&G(L)->l_registry), mtRef);
  if (ttistable(mtv)) {
    Table *mt = hvalue(mtv);
    u->metatable = mt;
    luaC_objbarrier(L, u, mt);
    if (gfasttm(G(L), mt, TM_GC) != NULL)
      luaC_checkfinalizer(L, obj2gco(u), mt);
  }
}

static char *push_blittable(lua_State *L, int mtRef,
                            const void *hdr, size_t hdrSize,
                            const void *payload, size_t payloadSize) {
  lua_lock(L);
  luaD_checkstack(L, 1);
  Udata *u = luaS_newudata(L, hdrSize + payloadSize);
#ifdef XZ_STANDARD
  // Match lua_newuserdata. Keep this value rooted during the stock GC
  // step, before assigning it to the finalization queue.
  setuvalue(L, L->top, u);
  L->top++;
  luaC_checkGC(L);
#endif
  char *dst = (char *)getudatamem(u);
  memcpy(dst, hdr, hdrSize);
  if (payloadSize > 0 && payload)
    memcpy(dst + hdrSize, payload, payloadSize);
  zlua_attach_ud_metatable(L, u, mtRef);
#ifndef XZ_STANDARD
  setuvalue(L, L->top, u);
  L->top++;
  luaC_checkGC(L);
#endif
  lua_unlock(L);
  return dst;
}

extern "C" void *xzlua_new_packed(lua_State *L, unsigned int size, int ref) {
  uint32_t header[] = {UINT32_MAX,size};
  return push_blittable(L,ref,header,sizeof(header),nullptr,size);
}
