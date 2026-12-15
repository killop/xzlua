ZLuaRuntimeLayout g_zlua_rt_layout = { 0, 0, 0, 0, 0, 0 };

LUA_API void zlua_ic_set_runtime_layout (uint32_t objPtrOffsetInUd,
                                         uint32_t byValPooledOffset,
                                         uint32_t byValPayloadOffset,
                                         uint32_t arrayLenOffset,
                                         uint32_t arrayDataOffset) {
  g_zlua_rt_layout.objPtrOffsetInUd = objPtrOffsetInUd;
  g_zlua_rt_layout.byValPooledOffset = byValPooledOffset;
  g_zlua_rt_layout.byValPayloadOffset = byValPayloadOffset;
  g_zlua_rt_layout.arrayLenOffset = arrayLenOffset;
  g_zlua_rt_layout.arrayDataOffset = arrayDataOffset;
  g_zlua_rt_layout.initialized = 1;
}
