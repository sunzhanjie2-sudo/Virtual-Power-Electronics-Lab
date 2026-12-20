# 虚拟电力电子实验室更新日志

## v0.24.0 · 2026-12-20

- 新增双 DSP 网络闭环。直流耦合单相 HERIC、同步电池桥和两路光伏可由整机 C 固件驱动通用开关网络。
- 按同一时间轴求解预充、采样锁存、主辅核中断、门极与保护。最大步长可调，旧工程保留快速逐开关模式。
- 原示波器增加五组闭环波形，可直接核对母线电流收支、电容 ESR、逆变采样和漏电封锁。
- 自主调试可从未达标记录复测MOSFET 或 IGBT 桥臂压降前馈，复验保护并逐帧核对 C 副本。命令行和 MCP 支持网络参数、波形与残差判据。

### 变更文件

- 新增（7）　`sampling/assets/controller_sil/network_bridge.h`、`sampling/closed_view.py`、`sampling/network_bridge.py`、`tests/test_closed_network.py`、`示例/网络闭环/6kW单相并网.json`、`示例/网络闭环/关闭前馈对照.json`、`示例/网络闭环/复测清单.json`
- 修改（31）　`AI自动化试验.md`、`README.md`、`sampling/assets/controller_sil/dsp_io.h`、`sampling/assets/controller_sil/network_mna.c`、`sampling/assets/controller_sil/pcs_sequence.h`、`sampling/assets/controller_sil/prototype.c`、`sampling/assets/controller_sil/pwm_plant.h`、`sampling/assets/controller_sil/virtual_mcu.h`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_logic.py`、`sampling/bench_view.py`、`sampling/debug_report.py`、`sampling/debug_view.py`、`sampling/dsp.py`、`sampling/dsp_view.py`、`sampling/lab.py`、`sampling/lab_batch.py`、`sampling/lab_debug.py`、`sampling/lab_report.py`、`sampling/native_controller.py`、`sampling/network.py`、`sampling/network_view.py`、`sampling/prototype.py`、`sampling/prototype_report.py`、`sampling/scope_data.py`、`sampling/signal_catalog.py`、`sampling/smoke.py`、`sampling/switch_record.py`、`sampling/virtual_mcu.py`、`scripts/lab_mcp.py`

## v0.23.0 · 2026-12-20

- 新增通用开关网络。按器件端子建立方程，支持从当前 PCS 工程提取主功率网络，也可编辑接线和激励，使用 10 个内置算例。
- 增加电路与示波器联动。点线测电压、点器件测电流，支持门极探测、框选缩放、末周期测量和两次波形叠加。
- 加入载波级 C 控制、PI 参考阶跃与本地自编控制器接口，原整机双 DSP 启停和保护试验保留。
- 支持步长减半复核、节点电流与能量残差、HTML 报告和 CSV 导出。命令行和 MCP 可修改数值网络并复测。

### 变更文件

- 新增（22）　`sampling/assets/controller_sil/network_control.h`、`sampling/assets/controller_sil/network_mna.c`、`sampling/network.py`、`sampling/network_examples.py`、`sampling/network_report.py`、`sampling/network_view.py`、`tests/test_network.py`、`示例/通用开关网络/LTspice参考.json`、`示例/通用开关网络/bdc.json`、`示例/通用开关网络/boost.json`、`示例/通用开关网络/buck.json`、`示例/通用开关网络/charge.json`、`示例/通用开关网络/cllc.json`、`示例/通用开关网络/dab.json`、`示例/通用开关网络/dc_three.json`、`示例/通用开关网络/feedback.json`、`示例/通用开关网络/heric.json`、`示例/通用开关网络/network_control.h`、`示例/通用开关网络/single.json`、`示例/通用开关网络/交叉核验.cir`、`示例/通用开关网络/使用说明.md`、`示例/通用开关网络/逆变级交叉核验.cir`
- 修改（11）　`AI自动化试验.md`、`README.md`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_view.py`、`sampling/native_controller.py`、`sampling/smoke.py`、`sampling/workbench.py`、`sampling_app.py`、`scripts/lab_mcp.py`、`tests/test_upgrade.py`

## v0.22.0 · 2026-12-19

- 实验菜单新增 AI 自主调试，可从当前并网工程、四相 BDC 欠压示例或自动化试验记录复现故障，按实测结果安排对照和补偿试验。
- 双 DSP 的 C 控制器新增 BDC 与逆变死区补偿，默认关闭。推荐前复验稳态、漏电、心跳、看门狗、光照变化和原工况判据，保留原死区与保护阈值。
- 新增母线能量与前后波形报告、推荐工程、固件副本和差异文件。有编译器时自动重编并逐帧核对，支持把原工况或推荐方案送回示波器。
- 命令行新增 --lab-debug、--lab-case，本地 MCP 新增 lab_debug，可继续读取复验窗口的原始波形。

### 变更文件

- 新增（5）　`sampling/debug_report.py`、`sampling/debug_view.py`、`sampling/lab_debug.py`、`tests/test_lab_debug.py`、`示例/双DSP/10-四相BDC欠压.json`
- 修改（15）　`AI自动化试验.md`、`README.md`、`sampling/assets/controller_sil/dsp_io.h`、`sampling/assets/controller_sil/dsp_model.h`、`sampling/assets/controller_sil/pcs_sequence.h`、`sampling/assets/help/examples.json`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_view.py`、`sampling/dsp.py`、`sampling/dsp_view.py`、`sampling/lab_view.py`、`sampling/smoke.py`、`sampling_app.py`、`scripts/lab_mcp.py`

## v0.21.0 · 2026-12-19

- 示波器的「实验」菜单新增 AI 自动化试验。可编辑清单，在工程副本上批量测试、停止后续任务，双击已完成的工况回到主示波器复测。
- 新增 Python 仪器接口和 EXE 命令 --lab-catalog、--lab-plan。按实际接线查测点、注入事件、读取逐开关记录，区分执行错误、未判定、未通过和通过。
- 支持母线容量、控制增益等参数扫描。电流环示例对每个增益另做漏电复验，只有两项都合格才排名。分开计量 DSP 封锁、使能撤销、整机锁定和继电器分断。
- 自动保存 HTML 波形报告、JSON 结果、工程副本、清单和 CSV。附五套试验示例、接口说明及可选的本地 MCP 适配脚本。

### 变更文件

- 新增（13）　`AI自动化试验.md`、`sampling/lab.py`、`sampling/lab_batch.py`、`sampling/lab_presets.py`、`sampling/lab_report.py`、`sampling/lab_view.py`、`scripts/lab_mcp.py`、`tests/test_lab_api.py`、`示例/AI试验/01-并网与保护.json`、`示例/AI试验/02-四相欠压复现.json`、`示例/AI试验/03-母线电容扫描.json`、`示例/AI试验/04-电流环增益扫描.json`、`示例/AI试验/05-四相死区与延时排查.json`
- 修改（6）　`README.md`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_view.py`、`sampling/smoke.py`、`sampling_app.py`

## v0.20.0 · 2026-12-19

- 双 DSP 单相功率图支持直接点击 LPV1、LPV2 和一至四相 Ldc 电感。新增电池分相电流与合流同测，修正 Boost 二极管与电感误用同一波形的问题。
- 逐管观察 QPV1、QPV2、电池桥 Q1 至 Q8 和 HERIC QH1 至 QH6。数字视图按实际相数分配最多 16 路，计入配置的驱动延时、死区与保护封锁。
- 母线电容 Cdc 增加纹波电压、充放电电流和周期有效值测点。总览保留积分步峰谷，电流有效值按每步时长和电流平方计算。
- 新增「器件测点」菜单和 LPV、Ldc、Cdc 接线端子。可按位号接入、按组同测或一键查看全部驱动。工程手册增加测点说明、波形与复核算例。

### 变更文件

- 新增（1）　`tests/test_device_probes.py`
- 修改（22）　`README.md`、`sampling/assets/controller_sil/dsp_model.h`、`sampling/assets/controller_sil/prototype.c`、`sampling/assets/controller_sil/pwm_plant.h`、`sampling/assets/controller_sil/virtual_mcu.h`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_canvas.py`、`sampling/bench_logic.py`、`sampling/bench_scope.py`、`sampling/bench_view.py`、`sampling/dsp.py`、`sampling/instruments.py`、`sampling/lab_panel.py`、`sampling/loop_drawing.py`、`sampling/loop_routes.py`、`sampling/scope_data.py`、`sampling/signal_catalog.py`、`sampling/smoke.py`、`sampling/switch_record.py`、`tests/test_signal_catalog.py`

## v0.19.0 · 2026-12-19

- 取消独立的 PWM 细看窗口。双 DSP 工况下，在原示波器用滚轮缩放，500 µs/div 及以下自动切到开关事件，最短 1 µs/div。双击总览直达 20 µs/div，再双击返回全程。
- 缩放保留探头、通道、双游标和触发位置。增加逐事件步进、慢放、就近单次触发和单周期峰峰值。当前窗口的测量与 CSV 共用变步长记录，均值和有效值按时间加权。
- 「更多」可定位并网正峰。「常用组合 → 开关与采样」可对照逆变桥与 LCL、L1 采样时序、换流与封锁、电池交错及双路 Boost。区分采样保持器和随 ADC 原码发布的锁存值。
- 内置 C 固件按 50 ms 保存求解状态，后台按需复算游标附近记录并与原试验核对。自编固件保留从启动复算。原有仪器设置时基兼容。

### 变更文件

- 新增（2）　`sampling/scope_data.py`、`tests/test_scope_events.py`
- 修改（22）　`README.md`、`sampling/assets/controller_sil/dsp_model.h`、`sampling/assets/controller_sil/prototype.c`、`sampling/assets/controller_sil/virtual_mcu.h`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_canvas.py`、`sampling/bench_logic.py`、`sampling/bench_scope.py`、`sampling/bench_view.py`、`sampling/dsp.py`、`sampling/dsp_view.py`、`sampling/instruments.py`、`sampling/lab_panel.py`、`sampling/loop_drawing.py`、`sampling/prototype.py`、`sampling/prototype_report.py`、`sampling/signal_catalog.py`、`sampling/smoke.py`、`sampling/switch_record.py`、`tests/test_signal_catalog.py`
- 删除（1）　`sampling/switch_view.py`

## v0.18.0 · 2026-12-18

- 整机双 DSP 改用逐开关 C 求解。单相 HERIC、交错电池桥和两路 Boost 分别按 PWM 边沿更新电流，共用直流母线。总览不再提供切回平均桥的入口。
- 新增「PWM 细看」。从示波器游标展开逆变、LCL、采样链、桥臂封锁、电池交错与光伏波形，标出载波区间和 IINV 锁存时刻，可导出原始子步 CSV。
- 总览直连通道叠加 100 µs 内的峰谷带。电感纹波进入采样、限流、比较器与有效值计算，驱动封锁后保留二极管续流。
- 更新工程手册、使用教程、架构说明与试验报告。默认 6 kW 工程增加 24 kHz 与 48 kHz 的纹波对照，并用同一桥端激励下的 LTspice 算例校核 LCL。

### 变更文件

- 新增（4）　`sampling/assets/controller_sil/pwm_plant.h`、`sampling/switch_record.py`、`sampling/switch_view.py`、`tests/test_switch_record.py`
- 修改（26）　`README.md`、`sampling/assets/controller_sil/dsp_model.h`、`sampling/assets/controller_sil/prototype.c`、`sampling/assets/controller_sil/virtual_mcu.h`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_logic.py`、`sampling/bench_scope.py`、`sampling/bench_view.py`、`sampling/dsp.py`、`sampling/dsp_view.py`、`sampling/lab_panel.py`、`sampling/loop_drawing.py`、`sampling/loop_map.py`、`sampling/native_controller.py`、`sampling/prototype.py`、`sampling/prototype_mcu_view.py`、`sampling/prototype_probes.py`、`sampling/prototype_report.py`、`sampling/prototype_view.py`、`sampling/signal_catalog.py`、`sampling/smoke.py`、`sampling/virtual_mcu.py`、`tests/test_lcl_bench.py`、`tests/test_loop_map.py`

## v0.17.1 · 2026-12-18

- 修复反复撤销或恢复采样电路后，后台仿真回收旧画布图像时可能出现的跨线程错误。关闭画布时立即在界面线程释放图像。
- 修复联合仿真切换工况重绘波特图时，共用频率轴短暂取到零下限的问题。

### 变更文件

- 修改（4）　`sampling/assets/help/handbook.html`、`sampling/diagrams.py`、`sampling/scope_view.py`、`sampling/smoke.py`

## v0.17.0 · 2026-12-18

- 新增「电路模型与接线」（Ctrl+G）。可在九种主功率拓扑中点选器件和导线，查看同网引脚、采样通道及主辅 MCU 分配，按位号或 IINV 等代号定位。
- 器件参数、并联支路、功率管类型及三相平衡桥支持预览和撤销。单相 HERIC 同步 Buck/Boost 实验台从接线提取等效参数，应用后在原游标时刻重算。
- 器件测量与节点电压分开接入示波器。修正 LTspice 滤波支路的 Cf、Rd 顺序，使 RC_L 对 N 的电压对应阻尼电阻压降。
- 新增主功率连接表 JSON 和 LTspice 独立网表 CIR，支持 --export-circuit 批量导出。功率及联合原理图逐脚核对接线，整机结果和网表可用主功率编号相互核对。
- 在教程、软件架构和工程手册中加入电路图、LCL 接线复测与电池支路等效算例，说明整机 C 模型和开关仿真的适用范围。

### 变更文件

- 新增（4）　`sampling/circuit.py`、`sampling/circuit_view.py`、`sampling/wiring.py`、`tests/test_power_network.py`
- 修改（23）　`README.md`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_canvas.py`、`sampling/bench_view.py`、`sampling/current_chain.py`、`sampling/diagrams.py`、`sampling/dsp.py`、`sampling/loop_drawing.py`、`sampling/ltspice_sampling.py`、`sampling/ltspice_schematic.py`、`sampling/power_editor.py`、`sampling/power_spice.py`、`sampling/prototype.py`、`sampling/prototype_report.py`、`sampling/pv_sim.py`、`sampling/smoke.py`、`sampling/virtual_mcu.py`、`sampling/workbench.py`、`sampling_app.py`、`tests/test_power_spice.py`、`tests/test_sampling_spice.py`

## v0.16.0 · 2026-12-16

- 修正 RSH_INV 的读数。它与逆变电感 L1 串联，IINV 调理、ADC、过流和电流环取 L1 电流，网端功率改用 L2 电流。当前整机实验中 EPS 断开。
- 双 DSP 的 C 平均模型分开求解 L1 电流、Cf 电压与 L2 电流。纳入阻尼电阻、绕组电阻和并网触点状态，可查看先合闸后使能、封锁后触点延迟断开的电容充放电。
- 总图新增「LCL 测点」。可直接点击或接探头，查看三路电流、中点、滤波电容、阻尼电阻、电感压降及网端瞬时功率，调整滤波器参数后可在同一时刻复测。
- 新增「实验 → LCL 三支路同测」，定位到 1279.8 ms。可切换同测三电流、电压对照、周期表和八路同测，或沿 IINV 进入采样电路。
- 信号库新增 13 项记录。周期表按求解器积分步累计有效值与并网有功。更新波形导出、试验报告、教程和工程手册，附合闸与分流校核示例。

### 变更文件

- 新增（1）　`tests/test_lcl_bench.py`
- 修改（23）　`README.md`、`sampling/assets/controller_sil/dsp_model.h`、`sampling/assets/controller_sil/prototype.c`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_canvas.py`、`sampling/bench_logic.py`、`sampling/bench_scope.py`、`sampling/bench_view.py`、`sampling/diagrams.py`、`sampling/dsp.py`、`sampling/dsp_view.py`、`sampling/instruments.py`、`sampling/lab_panel.py`、`sampling/loop_drawing.py`、`sampling/loop_map.py`、`sampling/loop_routes.py`、`sampling/prototype_report.py`、`sampling/signal_catalog.py`、`sampling/smoke.py`、`tests/test_dsp.py`、`tests/test_signal_catalog.py`

## v0.15.1 · 2026-12-16

- 撤销和重做元件修改后回到原来的子框，保留当前通道、图层、时基和可用的示波器接线。兼容性变化时只保留当前工况可用的测点。
- 切换工程或重建工作台时立即释放旧面板的图层、探头、虚拟 MCU 变量与波形图像，避免后台计算期间回收旧控件引起的停顿。

### 变更文件

- 修改（6）　`README.md`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_view.py`、`sampling/smoke.py`、`sampling/workbench.py`

## v0.15.0 · 2026-12-16

- 实验台改为分层闭环总图。上方是主功率电路，左下是双 DSP 与驱动，右下是采样与保护。点击子框逐级展开，沿路径或按 Backspace 返回。
- 采样分成六组共 23 个电路，标明 9 路整机记录与 14 路设计计算。支持在电路上接探头、修改元件、回算和撤销。切换图页保留接线与游标。
- 新增「实验 → BDC 采样与驱动」，定位到 815.9 ms，八通道对照一次量、调理、锁存、原码、回读、PWM、驱动后等效占空比和使能。
- 双 DSP 的 C 平均模型加入驱动传播延时和电池桥、逆变桥等效死区。保护封锁清除待生效指令。新增四组驱动后占空比记录，默认参数保持原结果。
- 可分别隐藏四类信号连线，事件表支持收起。更新使用教程、软件架构和离线工程手册，附反馈电容与等效死区复核算例。

### 变更文件

- 新增（4）　`sampling/loop_drawing.py`、`sampling/loop_map.py`、`sampling/loop_routes.py`、`tests/test_loop_map.py`
- 修改（16）　`README.md`、`sampling/assets/controller_sil/dsp_model.h`、`sampling/assets/controller_sil/prototype.c`、`sampling/assets/controller_sil/virtual_mcu.h`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_canvas.py`、`sampling/bench_view.py`、`sampling/diagrams.py`、`sampling/dsp.py`、`sampling/dsp_view.py`、`sampling/lab_panel.py`、`sampling/signal_catalog.py`、`sampling/smoke.py`、`tests/test_signal_catalog.py`

## v0.14.0 · 2026-12-16

- 软件更名为「虚拟电力电子实验室」。默认打开 6 kW 双 DSP 并网试验，左侧操作电路，右侧示波器支持独立窗口和停靠。
- 从 CH1 至 CH8 拖动探头接入电路或采样端子。支持差分、电流钳、校准、耦合、带宽和量程设置，可切换 16 路数字时序。
- 示波器增加独立保持、单次触发、边沿与窗口及脉宽条件、双游标、自动测量、参考波形、仪器设置存取和窗口 CSV 导出。
- 电池、电网与光伏可在当前时刻操作。C 模型支持失光和恢复，内置手动上电、继电器、控制链、Trip 与漏电等实验。
- 更新使用教程、软件架构和离线工程手册，补充接线、故障捕获与时序测量算例。

### 变更文件

- 新增（3）　`sampling/instruments.py`、`sampling/lab_panel.py`、`tests/test_instruments.py`
- 修改（22）　`README.md`、`sampling/architecture_map.py`、`sampling/assets/controller_sil/prototype.c`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/assets/sampling_methods.html`、`sampling/bench_canvas.py`、`sampling/bench_logic.py`、`sampling/bench_scope.py`、`sampling/bench_view.py`、`sampling/diagrams.py`、`sampling/dsp_view.py`、`sampling/project.py`、`sampling/prototype.py`、`sampling/signal_catalog.py`、`sampling/signal_view.py`、`sampling/smoke.py`、`sampling/workbench.py`、`sampling_app.py`、`scripts/build.ps1`、`scripts/release.py`

## v0.13.0 · 2026-12-15

- 仿真台新增信号库，按 Ctrl+L 在 10 类信号中搜索、排序或保存本次会话组合。双 DSP 模式共有 114 个观测量。
- 九路采样链可一键对照一次量、调理输出、锁存电压、ADC 原码和工程量回读。数字 IO 命令与触点反馈分列，新增四路 PWM 生效占空比。
- 优化长记录下的游标拖动、回放和缩放。虚拟 MCU 与双 DSP 在后台计算，输入未变可复用记录，支持取消更新和强制重算。
- 支持按当前波形顺序导出全程 CSV。工程手册和使用教程加入并网电流逐级校核、开关时序与数字 IO 观测示例。

### 变更文件

- 新增（3）　`sampling/signal_catalog.py`、`sampling/signal_view.py`、`tests/test_signal_catalog.py`
- 修改（16）　`README.md`、`requirements.txt`、`sampling/assets/controller_sil/dsp_model.h`、`sampling/assets/controller_sil/prototype.c`、`sampling/assets/controller_sil/virtual_mcu.h`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_canvas.py`、`sampling/bench_logic.py`、`sampling/bench_scope.py`、`sampling/bench_view.py`、`sampling/dsp.py`、`sampling/dsp_view.py`、`sampling/smoke.py`、`sampling/workbench.py`

## v0.12.0 · 2026-12-15

- 新增双 DSP 整机仿真，主核用 C 闭环控制电池桥、并网桥和两路 Boost，共用直流母线。辅核独立采样漏电并发送许可与心跳。
- 按 Ctrl+D 可配置两核时钟、中断预算、看门狗和控制参数，逐帧查看九路 ADC、四路 PWM 的写回、实际装载与取消。
- 新增 C 固件编辑、编译错误定位、Watch 内部变量和两次试验对比。支持导出两核帧表、波形、源码与离线报告。
- 新增九个双 DSP 示例和图解教程，可在拓扑点测并网和光伏电流，复现整流、遮阴、通信中断、漏电及复位重启。

### 变更文件

- 新增（14）　`sampling/assets/controller_sil/dsp_io.h`、`sampling/assets/controller_sil/dsp_model.h`、`sampling/dsp.py`、`sampling/dsp_view.py`、`tests/test_dsp.py`、`示例/双DSP/01-6kW并网.json`、`示例/双DSP/02-5kW整流充电.json`、`示例/双DSP/03-双路光照突降.json`、`示例/双DSP/04-漏电联锁.json`、`示例/双DSP/05-心跳中断.json`、`示例/双DSP/06-主核ISR停顿.json`、`示例/双DSP/07-PWM临界写回.json`、`示例/双DSP/08-心跳恢复和重新启动.json`、`示例/双DSP/09-写入后装载前封锁.json`
- 修改（22）　`README.md`、`sampling/assets/controller_sil/pcs_sequence.h`、`sampling/assets/controller_sil/prototype.c`、`sampling/assets/controller_sil/virtual_mcu.h`、`sampling/assets/help/architecture.html`、`sampling/assets/help/examples.json`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_logic.py`、`sampling/bench_scope.py`、`sampling/bench_view.py`、`sampling/diagrams.py`、`sampling/native_controller.py`、`sampling/prototype.py`、`sampling/prototype_mcu_view.py`、`sampling/prototype_report.py`、`sampling/prototype_view.py`、`sampling/smoke.py`、`sampling/virtual_mcu.py`、`sampling/workbench.py`、`sampling/workspace.py`、`tests/test_upgrade.py`

## v0.11.0 · 2026-12-15

- 仿真台右上角新增字号选择，默认 16 px，提供 12 至 22 px 六档，与计算页共用并自动记住上次选择。
- 按 Ctrl 加号或减号调整字号，Ctrl + 0 恢复默认。调整时保留当前试验、游标和波形，无需重新计算。
- 放大仿真台测点读数、波形和事件表，功率与采样页的输入和结果表同步调整。小窗口自动收紧工具栏，区分继电器命令和触点。

### 变更文件

- 新增（2）　`sampling/display.py`、`tests/test_display.py`
- 修改（13）　`README.md`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/bench_canvas.py`、`sampling/bench_scope.py`、`sampling/bench_view.py`、`sampling/diagrams.py`、`sampling/editor.py`、`sampling/power_editor.py`、`sampling/smoke.py`、`sampling/theme.py`、`sampling/workbench.py`、`sampling_app.py`

## v0.10.1 · 2026-12-15

- 预充超时诊断分别标出故障发生时刻和允许的预充时长。回读电压保留两位小数，可直接与波形游标核对。
- 更新预充算例。默认工程和延后启动工程都按实际进入预充的时刻计时。

### 变更文件

- 修改（6）　`README.md`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/bench_logic.py`、`sampling/smoke.py`、`tests/test_logic_bench.py`

## v0.10.0 · 2026-12-15

- 默认单相 HERIC 同步 Buck/Boost 工程直接进入 PCS 仿真台。在同一页运行、点测、回放和注入故障。其他拓扑保留独立开关分析。
- 新增只上电待命工况、右键操作、双击改参数和事件时间。可定位首个故障，查看预充、复位受阻原因并对照继电器命令和触点反馈。
- 主界面与试验详情共用一次 C 仿真的记录和游标。可对照调理输出、ADC 码、使能请求和驱动封锁，虚拟 MCU 还可查看实际装载的比较值。
- 工程手册和使用教程增加带图操作实例，说明整机平均模型与开关分析的适用范围。

### 变更文件

- 新增（5）　`sampling/bench_canvas.py`、`sampling/bench_logic.py`、`sampling/bench_scope.py`、`sampling/bench_view.py`、`tests/test_logic_bench.py`
- 修改（10）　`README.md`、`sampling/assets/controller_sil/prototype.c`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/prototype.py`、`sampling/prototype_report.py`、`sampling/prototype_view.py`、`sampling/smoke.py`、`sampling/workbench.py`

## v0.9.0 · 2026-12-14

- 启动、新建或打开工程后直接进入电路图与波形。默认收起输入，可拖动分隔线、分区放大，并快速进入控制器和整机试验。
- 电路图可点测电压、电流和理想开关状态。Shift 增减曲线，Ctrl 选同参考的两点做差。A/B 游标与拓扑、读数同步。系统架构也可开启波形探针。
- F5 新增整机拓扑探针，可对照母线、ADC 回读、功率及驱动使能。点继电器同时查看命令、触点反馈和动作延迟。工程手册第 1 章新增两组点测示例。

### 变更文件

- 新增（4）　`sampling/power_probes.py`、`sampling/probes.py`、`sampling/prototype_probes.py`、`tests/test_probes.py`
- 修改（10）　`README.md`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/diagrams.py`、`sampling/power_editor.py`、`sampling/power_views.py`、`sampling/prototype_view.py`、`sampling/smoke.py`、`sampling/workbench.py`、`sampling_app.py`

## v0.8.1 · 2026-12-14

- 修复工程手册第 11 章「虚拟 MCU 与电池桥」的目录定位和滚动高亮。可直接跳到逐帧时序、预充过流及 C 固件算例。

### 变更文件

- 修改（2）　`sampling/assets/help/handbook.html`、`tests/test_handbook.py`

## v0.8.0 · 2026-12-14

- 新增 F5「虚拟 MCU」。读取 F7 的 IBAT、VBUS 和整帧时序，逐帧查看 ADC 锁存、C 中断写回与 PWM 实际装载。可调中断延迟、计数时钟和电流时间常数。
- 电池桥可切换到平均电感模型。用实际比较值更新电流和母线，显示指令限幅后的电流过冲及比较器动作。保留快速模型，兼容原有整机工程。
- 可另存、编译并运行本地 C99 整机状态机与电池桥中断。导出包增加逐帧记录和实际固件。工程手册第 11 章新增中断延迟与预充对照。

### 变更文件

- 新增（6）　`sampling/assets/controller_sil/virtual_mcu.h`、`sampling/prototype_mcu_view.py`、`sampling/virtual_mcu.py`、`tests/test_virtual_mcu.py`、`示例/虚拟样机/6kW虚拟MCU.json`、`示例/虚拟样机/虚拟MCU时序对照.json`
- 修改（11）　`README.md`、`sampling/assets/controller_sil/pcs_sequence.h`、`sampling/assets/controller_sil/prototype.c`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/native_controller.py`、`sampling/prototype.py`、`sampling/prototype_report.py`、`sampling/prototype_view.py`、`sampling/smoke.py`

## v0.7.0 · 2026-12-14

- 新增 F5「PCS 虚拟样机」。单相 HERIC 搭配同步 Buck/Boost 时，可从母线 0 V 开始，逐步观察辅助供电、自检、预充、并网、运行与停机。
- 读取主功率、VBUS 采样与 F7 时序。用内置 C 状态机对照命令、触点、ADC 回读和功率波形，可暂停注入断网、Trip、电池限流等故障并验证复位。
- 提供 12 组试验与自由编排。可将设置写入工程，导出离线报告、完整波形、C 源码及批量复算清单。F2 教程与工程手册第 11 章增加操作算例。

### 变更文件

- 新增（8）　`sampling/assets/controller_sil/pcs_sequence.h`、`sampling/assets/controller_sil/prototype.c`、`sampling/prototype.py`、`sampling/prototype_report.py`、`sampling/prototype_view.py`、`tests/test_prototype.py`、`示例/虚拟样机/6kW虚拟样机.json`、`示例/虚拟样机/整机试验清单.json`
- 修改（10）　`README.md`、`sampling/assets/help/architecture.html`、`sampling/assets/help/handbook.html`、`sampling/assets/help/tutorial.html`、`sampling/native_controller.py`、`sampling/project.py`、`sampling/smoke.py`、`sampling/study_batch.py`、`sampling/workbench.py`、`sampling/workspace.py`

## v0.6.0 · 2026-12-14

- 新增「帮助 → 工程手册 · 结构、功能与计算方法」。可用浏览器离线查阅 16 章，检索公式与测点、放大插图并按 A4 打印。
- 手册提供 12 个交互区与 8 份工程副本。可调反馈电容、比较 91 个 ADC 采集窗、逐拍回放 1200 次中断并对照整定前后结果。

### 变更文件

- 新增（2）　`sampling/assets/help/handbook.html`、`tests/test_handbook.py`
- 修改（2）　`sampling/smoke.py`、`sampling/workbench.py`

## v0.5.2 · 2026-12-14

- 修复从 PV 等无扫频记录切换到 Buck 整定时，原来的提示文字残留并遮挡相位曲线的问题。

### 变更文件

- 修改（3）　`sampling/scope_view.py`、`sampling/smoke.py`、`tests/test_joint_lab.py`

## v0.5.1 · 2026-12-14

- 统一联合仿真与批处理复验的工程指纹，修复相同输入在整数和浮点表示之间转换造成的差异。
- 联合仿真记录标出推荐方案，并在同页展示对应的电流和扫频曲线。小屏复核会先放大 MCU 与电池器件区再检查标注。

### 变更文件

- 修改（4）　`sampling/joint_export.py`、`sampling/joint_sim.py`、`sampling/smoke.py`、`tests/test_joint_lab.py`

## v0.5.0 · 2026-12-14

- 新增 F6 联合仿真与整定。使用工程采样前端、F7 时序、F9 算法和 F12 内置 C 控制器运行单相 HERIC，支持逆变和整流。
- 加入 ADC 卡码、码偏移、ISR 延时和 PWM 封锁试验。示波器支持开关相位回放、区间测量、频谱、CSV 对照和 WFS 双向交换。
- 按 ADC 与 PWM 重复时序进行小信号扫频。自动搜索电流环带宽，固定控制器复核标称、母线和 L1 偏差。可将推荐值写入 F9，扫频存入 F10。
- 可调用本机独立安装的 PWR_SIM_YS。按本工程 PV1 或 PV2 生成单路 Boost 网表、复核伏秒并回放 IB 采样，也可运行四个原版算例和 Buck 自动整定。
- 结果包包含工程快照、控制器 C 文件、波形、事件、验收记录和批量复算清单。F2 教程、F3 功能树及离线架构手册同步更新。

### 变更文件

- 新增（10）　`sampling/joint_export.py`、`sampling/joint_sim.py`、`sampling/joint_view.py`、`sampling/lab_scope.py`、`sampling/pv_sim.py`、`sampling/pwr_link.py`、`sampling/scope_view.py`、`sampling/virtual_fra.py`、`tests/test_joint_lab.py`、`示例/联合仿真/联合复验清单.json`
- 修改（15）　`README.md`、`sampling/architecture_map.py`、`sampling/architecture_view.py`、`sampling/assets/help/architecture.html`、`sampling/assets/help/tutorial.html`、`sampling/controller_sil.py`、`sampling/digital_control.py`、`sampling/project.py`、`sampling/sil_plant.py`、`sampling/smoke.py`、`sampling/study_batch.py`、`sampling/workbench.py`、`sampling/workspace.py`、`sampling_app.py`、`tests/test_architecture_map.py`

## v0.4.0 · 2026-12-12

- 首页和帮助新增「软件架构图」入口，按 F3 可切换设计流程图与软件功能树，查看联检、修正和控制验证的关系。
- 功能树按 5 组组织 25 个入口，双击进入对应功能或说明。采样节点可选当前工程测点，不适用的功能标明原因。
- 两张图支持缩放、平移、键盘导航和 SVG 导出。离线架构手册第 1 章可点图查阅对应章节。

### 变更文件

- 新增（4）　`sampling/architecture_map.py`、`sampling/architecture_view.py`、`scripts/sync_architecture.py`、`tests/test_architecture_map.py`
- 修改（7）　`README.md`、`sampling/assets/help/architecture.html`、`sampling/assets/help/tutorial.html`、`sampling/manual.py`、`sampling/smoke.py`、`sampling/workbench.py`、`sampling/workspace.py`

## v0.3.0 · 2026-12-12

- 首页汇总工况联检与首样风险，可点击筛选，画布可分区放大。Ctrl+K 查功能、测点或引脚，提供 9 个离线示例副本。
- 主功率与采样支持带单位输入。编辑菜单可撤销、重做最近 20 步工程修改，支持 Ctrl+Shift+S 另存。
- 模拟链按多极点积分白噪声，显示整链半功率点、相位和群延迟，支持按目标截止频率试配反馈电容。
- SAR 首样计入引脚电容和保持电容的电荷共享。F8 单列满幅残差，并按 ADC 时钟试配采集窗。
- 帮助菜单新增可检索的使用教程和软件功能架构，更新 F1 公式说明。Word 和 Excel 报告标明软件版本与首样筛查结果。
- 与上版清单相比，三份 LTspice RAW 波形在升级前已缺失。配套 ASC 原理图仍保留。

### 变更文件

- 新增（8）　`sampling/assets/help/architecture.html`、`sampling/assets/help/examples.json`、`sampling/assets/help/tutorial.html`、`sampling/engineering.py`、`sampling/filter_design.py`、`sampling/sar.py`、`sampling/workspace.py`、`tests/test_upgrade.py`
- 修改（15）　`README.md`、`sampling/adc_scan.py`、`sampling/assets/sampling_methods.html`、`sampling/comparison.py`、`sampling/diagrams.py`、`sampling/editor.py`、`sampling/manual.py`、`sampling/model.py`、`sampling/operating_review.py`、`sampling/operating_review_view.py`、`sampling/report.py`、`sampling/smoke.py`、`sampling/theme.py`、`sampling/workbench.py`、`scripts/build.ps1`
- 删除（3）　`示例/PV电流复核/PCS_dc_single_单文件.raw`、`示例/主功率仿真/HERIC_电网整流.raw`、`示例/功率与采样联合仿真/HERIC_逆变_母线与电流.raw`

## v0.2.0 · 2026-12-06

- 主窗口标题和 Windows EXE 属性显示软件版本，帮助菜单可按版本查看更新说明和变更文件。
- 成功打包后自动登记新增、修改和删除的文件，生成 CHANGELOG.md。相同内容再次构建沿用原版本。
- 发布时可用 -Change 填写多条说明，用 -Bump 选择修订号、次版本或主版本。

### 变更文件

- 新增（4）　`AGENTS.md`、`sampling/release_view.py`、`scripts/release.py`、`tests/test_release.py`
- 修改（5）　`README.md`、`sampling/__init__.py`、`sampling/smoke.py`、`sampling/workbench.py`、`scripts/build.ps1`

## v0.1.0 · 2026-12-06 · 基线登记

- 登记已交付的单相 HERIC 工作台。F12 可执行 C99 电流控制器，仿真并网逆变和整流，并导出开关波形与逐次中断记录。
- 该基线已有主功率拓扑与采样保护计算、ADC 扫描、环路扫频、磁件拟合、LTspice 和报告导出。
