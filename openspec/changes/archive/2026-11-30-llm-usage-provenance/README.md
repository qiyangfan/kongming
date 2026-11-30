# llm-usage-provenance

kongming 直连 LLM 用量的出口归因与非计费上报：`via=direct` 且显式开启时，
把 model/tokens 作为 `kind=LLM` 非计费事件推给锦官；经 muniu 的调用不报，
计费行仍只由 muniu 上报。默认关闭，零回归。