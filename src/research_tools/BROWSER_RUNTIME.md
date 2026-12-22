# 本机浏览器启动与恢复

**首次启动前先选环境。** 核对当前任务授权、运行环境及可复用的结果。macOS 下 `CODEX_SANDBOX=seatbelt`，以及 Antigravity 沙箱环境（`ANTIGRAVITY_AGENT` 启用且存在 `exebox-cert-*` 沙箱代理证书或内核 Seatbelt 拒绝 `mach-register`）均表示已知受限。其他环境按宿主提供的限制和已验证条件判断。新任务、新进程、无头模式及更换浏览器都不解除原有限制。

已知沙箱内启动受限时，禁止试启动或修改环境标记规避检查。确需浏览器且在任务授权内，首次就申请在沙箱外执行必要的最小命令，经工具批准后执行。审批拒绝或无可用环境时，记录受影响的目标、原因与恢复条件，继续独立步骤。

- **本地渲染。** 已有同版且覆盖所需范围的预览时直接离线验收。补做时只渲染指定本地材料，使用新输出目录。本地渲染权限不扩展到网络采集。
- **网络采集。** 先用适用的 HTTP、接口或 RSS。仍需浏览器核实的动态页、空框架或未取得的正文，沿原任务和已核目标在获准环境接续。保留已有尝试，分开记录未启动、页面访问失败和内容缺失。

使用固定工具及其浏览器池。临时 Python 脚本从 [src.research_tools.browser_runtime](browser_runtime.py) 导入 `launch_chromium`，用 `launch_chromium(p, headless=True)` 传入 Playwright 实例及所需参数，异步调用加 `await`。禁止直接调用底层启动方法或用固定失败回调替代实际核查。仅复用本任务实例，不接管用户个人浏览器。

若启动日志显示 `MachPortRendezvousServer` 的 `bootstrap_check_in` 报 `Permission denied (1100)`，按启动权限受限处理。仅见进程以 `SIGABRT` 或 `SIGTRAP` 退出时，记录启动崩溃，原因待核。这两类故障在条件不变时均停止后续启动，[公共采集工具](README.md#官方入口采集)和新闻采集在同批内阻止重复启动并保留原因。单独的 `TargetClosedError` 不足以判定权限拒绝或崩溃。
