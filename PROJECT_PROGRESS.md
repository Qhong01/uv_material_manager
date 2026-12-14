# UV Material Manager 项目进度与交接

更新：2026-10-28 23:50（中国标准时间）

## 2026-10-28 晚：UV 越界标注闪烁修复（已 GUI 实测）

- 用户反馈开启“显示 UV 拉伸/正反”后，选择/移动有问题的物体时越界标注持续闪烁。
- 根因：拉伸/正反操作符会选中问题面并**停留在编辑模式**；其 loop 颜色写入在编辑模式下没有回声保护，形成约 1.1 s 的自维持 depsgraph 刷新环。`uv_bounds_checker` 把每个颜色写入当成 UV 变化，隐藏并重建标注；7 网格批次还会被反复打断。
- 改动：`uv_bounds_checker.py` 保留最后一次完整结果、只在编辑网格集合变化时清除；新增**一次性字符串 echo token**（`time.monotonic_ns()`，`StringProperty` 精确比较），同一 token 只吞一个 depsgraph callback，后续真实 UV 事件仍刷新。`model_checker/diagnostic.py` 为编辑模式颜色写入补上时间戳与 token，并在 UV 层数据长度异常时跳过刷新。未引入全网格签名/verify 遍历。
- 证据：`../scratch/UV_BOUNDS_FLICKER_REPORT.md`、`../scratch/uv_bounds_gui_acceptance.json/.log`、`../scratch/uv_color_echo_probe.json/.log`、`../scratch/uv_flicker_probe.log/.json`。
- 最终 GUI 结果：8 对象 / 68,096 面 / 272,384 loop；Object Mode 连续选择+移动 4.2 s **0 重扫**；编辑模式静置（拉伸/正反开启）约 3.5 s **0 重扫**，6 张截图哈希一致；1200 loop UV 改动发布延迟 243/222 ms；UV 层切换 126/220 ms；撤销/重做真实执行并恢复扫描；保存时写入文件的栅格为 DYNAMIC (1,1)。专项用例：颜色写入后 54.1 ms 改 UV、随后完全静止，结果仍更新为 count=600。
- 未验证边界：仅 Blender 5.2；5.0/5.1 未运行；真实鼠标拖拽+Ctrl+Z 未逐键录制；若颜色写入与真实 UV 编辑被 Blender 批进完全同一个 depsgraph callback，仅凭 token 无法区分；脚本化编辑模式保存时活动网格 UV 层数据出现 Blender 侧 0 长度边界现象，真实 Ctrl+S 重开待人工确认。
- 同步状态：Blender 5.2 安装目录现为指向本工作区插件目录的 Windows Junction，之后工作区修改会直接反映到安装目录。旧安装目录完整保存在 `C:\Users\xiaohong\AppData\Roaming\Blender Foundation\Blender\5.2\scripts\addons\uv_material_manager.pre-junction-20261028-2340`。Blender 已加载的模块仍需完整重载或重启。

## 当前目标与状态

本插件已整合 UV 层、材质、修改器、快捷工具和模型检查等功能。最近正在完善 UV 编辑器侧栏的“检查 → UV 越界检查”：用户只需按一个开关，开启后自动检测编辑中的 UV 面角是否超出首个 `[0, 1] × [0, 1]` 瓦片，并为越界瓦片扩展或绘制背景标注；关闭后清除标注、恢复该 UV 编辑器原有栅格。没有手动刷新按钮，不改 UV 坐标、选择、隐藏或编辑模式。当前版本**已实现并通过自动化测试；2026-10-28 晚的闪烁修复已通过 Blender 5.2 GUI 复杂场景实测，仍待用户在实际工程中验收手感**。

## 实现位置

- `uv_bounds_checker.py`：单开关 `uvmm.toggle_uv_bounds`、越界扫描、逐网格缓存、变更驱动自动更新、限时分片、GPU 标注、栅格保存/恢复及生命周期清理。
- `ui.py`：UV 编辑器“UV层管理”下方的“检查”面板入口，调用上述模块绘制；本轮自动更新改动未修改该文件。
- `__init__.py`：上述模块的注册与注销；本轮自动更新改动未修改该文件。

开启后首次全量检查；后续 `depsgraph_update_post` 仅标记发生变化的编辑网格，短暂合并连续更新，再只重扫脏网格。扫描在 timer 中按约 8 ms 预算分片，面板和 GPU 绘制回调不遍历网格。结果完整且属于当前编辑状态时才发布；进行中显示“正在自动检查”。关闭时释放 timer、扫描任务、缓存和标注。UV 选择变化也可能触发网格更新事件，因此它可产生一次同网格重扫，但不会重扫全部对象。

## 已验证（Blender 5.2.0 LTS，Windows）

DeepSeek Harness（实测模型 `deepseek-flash`）实际修改工作区并运行 Blender GUI 压力脚本；随后 Codex 对最终源码重跑了多对象压力与边界回归。测试脚本和原始结果在 `../scratch/`：`uv_bounds_stress.py/.json`、`uv_bounds_single_1m.py/.json`、`uv_bounds_edges.py/.json`。

| 场景 | 实测结果 |
| --- | --- |
| 40 对象、256,000 面、1,024,000 UV 面角 | 首次完整结果约 1.47 秒；分 120 片，最长单次 timer 回调 8.18 ms |
| 同场景静置 10 秒 | 新增扫描 0 次；该次复跑测得 CPU 时间 0.0 秒（计时精度内） |
| 只改其中一个网格（25,600 面角） | 只重扫 1 个网格；结果延迟约 159 ms；最长单次回调 8.06 ms |
| 连续 50 次修改 | 合并为 1 次扫描，未出现扫描队列积压 |
| 单个 1,000,000 面角网格 | 首次完整结果约 1.31 秒；首次单次峰值约 39.54 ms；局部修改后完整结果约 1.11 秒，局部回调峰值约 8.24 ms |
| 关闭开关 | 清空结果、网格/GPU 缓存和定时器，恢复原栅格 |

另已验证：无 UV 层、隐藏面、共享网格去重、选择/UV/模式保持、物体/编辑模式切换、重复开关、场景切换、两个 UV 编辑器互不覆盖、保存重开、脚本化 undo/redo，以及插件注册/注销两轮。注册验证加载了 Blender 5.2 实际安装路径。测试记录只能证明这些受控场景，不能等同于用户工程的实际体验。

## 未验证与已知边界

- 用户真实复杂 `.blend` 场景中的视觉效果和交互流畅度仍待手动验收；真实 UI 中 Ctrl+Z 的 UV-only 撤销尚未直接按键验证。
- 单个百万面角网格首次准备编辑 BMesh 时仍有约 40 ms 一次性峰值；后续分片回调较短，但完整结果需要约 1 秒。不能承诺所有模型规模均零卡顿。
- 场景切换后的栅格恢复由约 0.35 秒的轻量检查完成，并非严格同帧。
- 标注仅画在开启检查的那一个 UV 编辑器；保存并重开 `.blend` 后开关默认为关闭。
- 仅验证 Blender 5.2；5.0/5.1 尚未测试。未上传 GitHub。
- DeepSeek 最后一轮文字汇总遇到两次 `TRANSPORT` 连接错误；其修改和压力测试文件已落盘，Codex 另行重跑了最终代码的多对象压力与边界用例。不要把连接错误当作 Blender 功能错误。

## 工作区与安装目录（交接时必须先核对）

工作区：`C:\Users\xiaohong\Documents\Blender插件创建\uv_material_manager`。

Blender 5.2 实际加载目录：`C:\Users\xiaohong\AppData\Roaming\Blender Foundation\Blender\5.2\scripts\addons\uv_material_manager`。

安装目录 `C:\Users\xiaohong\AppData\Roaming\Blender Foundation\Blender\5.2\scripts\addons\uv_material_manager` 现为 Windows Junction，目标是工作区目录 `C:\Users\xiaohong\Documents\Blender插件创建\uv_material_manager`。旧安装副本完整备份在同级 `uv_material_manager.pre-junction-20261028-2340`。Blender 5.2 后台加载核验确认安装模块路径经 Junction 指向工作区；对已运行的 Blender 进程仍需完整重启，或使用 `../tools/reload_addon.py` 完整卸载、清模块、重载。

## 新对话建议起点

先读取本文件与根目录 `AGENTS.md`、`BLENDER_ADDON_CODING_STANDARDS.md`，核对当前源文件和安装副本，再根据用户实际试用反馈处理。若用户要求继续开发，先商定需求、实现方案和验收标准，再按工作区规约派发给本机 DeepSeek Harness 或 Google Antigravity；审查实际改动和 Blender 验证，不要凭模型文字结论直接发布或上传。
