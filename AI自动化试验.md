# 虚拟电力电子实验室 · AI 自动化试验

整机调试接口针对直流耦合单相 HERIC、双路 Boost、1 至 4 相同步 Buck/Boost 和双 DSP。桌面、命令行和 Python 共用同一条 C 求解链。所有结论仅适用于给定工程与行为模型。门极为逻辑量，未覆盖实际栅压、寄生、器件损耗与热验证。

## 双 DSP 网络闭环

**复现实验**　使用 6 kW 单相并网工程，直流母线目标 420 V，控制器使用内置 C 固件。命令在软件根目录执行，输出目录须为新路径。

```powershell
.\虚拟电力电子实验室.exe --lab-plan .\示例\网络闭环\复测清单.json --lab-output .\结果\网络复测
.\虚拟电力电子实验室.exe --lab-plan .\示例\网络闭环\关闭前馈对照.json --lab-output .\结果\前馈对照
.\虚拟电力电子实验室.exe --lab-debug .\结果\前馈对照\result.json --lab-case 1 --lab-output .\结果\前馈调试
```

第二条命令保留关闭前馈时的功率偏差，预期返回 4。第三条从这份未达标记录开始。调试器锁定原判据，先复现，再尝试按桥臂导通路径估算压降。候选还须通过并网、漏电、心跳、看门狗、光照阶跃和原工况复验。用 `report.html` 查验理由与波形。复验失败时保留原方案。

**输入与判读**　在 `lab_run` 的工况 `set` 中设置 `dsp.network_ns`。0 采用快速逐开关模型，250 至 2000 为网络积分步长上限，单位 ns。边沿、锁存和中断可将步长进一步分割。`dsp.ron_comp` 为 0 至 1.5 的前馈倍数，1 表示按桥臂导通路径估计，0 关闭。MOSFET 有功区间按两管导通电阻估计。IGBT 用电网电压除以母线电压估算有功区间比例，逆变按两只 IGBT、反向按两只反并联二极管、旁路按一管一二极管计算，电流过零处在 ±2 A 内平滑过渡。实际导通电阻取自工程，前馈不改器件参数。网络模式不再对各端口额外乘固定效率。

| 信号或字段 | 方向、单位和校核方法 |
|---|---|
| `net_bdc_a`、`net_inv_a` | 前者以电池桥注入 DC+ 为正，后者以逆变级从 DC+ 取流为正，单位 A |
| `cap_a`、`storage_v` | 充电为正。端电压 `bus_v` 减内部电压 `storage_v` 等于电容电流 `cap_a` 乘 ESR。电流用 A，电阻用 Ω，电压用 V |
| `net_kcl_a` | 同一时刻预充、电池桥和两路光伏注入之和，减去逆变级取流、充电和泄放电流，单位 A |
| `network.kcl_peak_a` | 清单限值键，检查全网络节点最大电流残差，示例上限 10 µA。数值守恒不能替代实测精度校准 |
| `network_solver` | 批次结果与 MCP 的 `lab_result` 内含步长、步数、迭代、重试、残差和电路标识。批次的 `network` 仍是主功率连接表摘要，单个 `run.json` 的 `network` 则为诊断对象 |

**器件对照**　在同一个工况的 `set` 中指定 `power.switch_device` 为 0（MOSFET）或 1（IGBT），同时选用非零 `dsp.network_ns`。可改变 `power.bus_esr_mohm`、`power.mos_r_mohm`、`power.igbt_vce_v` 等参数。目录标注「网络闭环」的器件参数只供网络模式使用，快速模式将拒绝此类试验，避免比较无效。

**适用范围**　固件运行在本机 C 宿主，采样以等效一阶调理、锁存与量化表示。光伏输入有光照时预置开路电压，交流使能前隔离。封锁后半导体可续流，机械触点理想分断时将已隔离绕组电流置零。EPS 断开，漏电由工况注入。该闭环适用于直流耦合单相 HERIC、同步电池桥和两路 Boost。独立网络的手工改线与其他拓扑不会自动接入双 DSP。

## 通用开关网络试验

验证电感纹波、驱动死区、LCL 分流、母线耦合时，使用独立开关网络。整机故障复现与保护判断继续使用下文的双 DSP 接口。

```powershell
.\虚拟电力电子实验室.exe --net-run bdc --net-output .\结果\双相基线 --net-check
.\虚拟电力电子实验室.exe --net-run ".\示例\通用开关网络\feedback.json" --net-output .\结果\参考阶跃
```

每轮使用新目录。`--net-run` 可填写算例名、网络 JSON 或 PCS 工程 JSON。成功返回 0。失败时检查退出码和新目录内的 result.json，已存在的目录不会覆盖。

本地 MCP 服务沿用下文启动方式。调用 `network_run(example="bdc", refine=True)` 读取 model、result、report 和本次 run 编号。复制 model，找到 parts 中 ref 为 L_BDC1 的项，将 value 从 0.000330 改为 0.000363，再调用 `network_run(model=修改后的对象, refine=True)`。对照 `result.last_cycle.measurements["I(L_BDC1)"].pp`、`I(C_DC)` 与 `V(DC_P)`，确认两次的载波与窗口一致。可用 `network_trace(run=编号, offset=-32, count=32)` 取末尾 32 行，每次最多 200 行。MCP 只接受数值模型，不运行用户 C 文件。

- `measurements` 统计全程。`last_cycle` 是记录末尾一个第一组载波周期，时长不足一周期时省略。多频电路须按目标支路重新选窗。
- `refined.delta` 是最大步长减半后全程均值、有效值、峰峰值和终值的变化。还要检查 `kcl_peak_a`、`energy.relative_pct`、`edge_regularizations` 与 `retries`。这些量反映数值一致性，无法单独确认器件模型准确。
- 对同一时刻的两行保留原顺序。前一行是换流前，后一行是换流后。事件边沿之间是非均匀采样，积分必须按时间加权。
- 算例可选 `buck`、`boost`、`feedback`、`bdc`、`charge`、`single`、`heric`、`dc_three`、`dab`、`cllc`。MCP 另可用 `current` 读取服务启动时指定的工程文件。详见[网络试验说明](示例/通用开关网络/使用说明.md)。

## 快速开始　自主调试

从示波器上方打开「实验 → AI 自主调试」，选择「四相 BDC 欠压示例」或「当前工程」，点击「开始调试」并选择结果的上级目录。已有失败记录时，可在「AI 自动化试验」中选中并网工况并点「调试此项」，原来的测量窗口和判据会随工况一起复验。

先看首发故障，再比较原工况、对照和候选。对照组一次隔离一个死区。候选保持功率目标、死区、传播延时及保护设置，只改变控制补偿系数，网络闭环下还可调整桥臂压降前馈。原工程与推荐方案都可送回示波器。末端功率取记录终点，周期有功取最后一个完整运行周期，故障停机时这两项可能不同。

本地规则依据每轮 C 仿真结果决定下一步。内置策略覆盖双 DSP 单相 HERIC 同步 Buck/Boost 并网工程的死区与导通压降相关问题。只在全部复验通过且需要修改时输出 recommended.json。若本机有编译器，会将补偿系数写入 C 副本，重新编译并逐帧比对。外部 AI 可通过本地 MCP 的 lab_debug 接口调用。

### 调试器如何选择下一轮

1. 复制工程并锁定验收范围。要求内置双 DSP 固件、dsp_run 并网跟踪、无附加事件、时长至少 2100 ms。保护动作只在另设的复验工况中注入。原始工程、清单和 C 文件不会被修改。
2. 比较故障前一帧与约一个电网周期之前的储能。正功率方向取流入母线，端口净输入为 BDC 加光伏减逆变取电。电容储能变化为 C(V末² − V初²)/2，C 用 F、V 用 V，结果为 J。它还包含预充和泄放支路的影响。每行端口功率是截至该帧的前 100 µs 均值。
3. 发现母线欠压或建立异常时，临时隔离 BDC 死区。对照支持该假设才调整高侧占空比。若母线恢复后有功仍偏低，再做逆变死区对照。策略按实测响应决定是否继续调整，最多进行三轮逆变补偿试验。预充、比较器、通信等其他首发故障保留证据，交给工程师核查。
4. 控制前馈量等于无量纲系数 k 乘以死区占实际 PWM 周期的比例，再乘以限幅到 ±1 的电流方向。BDC 在高侧占空比上减去前馈，使用 IBAT 总电流，过零平滑范围取 2 A 与 0.7 倍各相预计纹波幅度之和中的较大值。逆变侧在调制指令上加前馈，使用 IINV 采样值，过零平滑范围为 ±2 A。k 的搜索初值和过零范围属于仿真模型经验参数。旧工程缺省 k 为零。
5. 只有跟踪误差不超过目标绝对值的 3% 或 50 W 中较大者、周期均压偏差不超过 2% 且通过内核检查的工况，才能进入独立复验。候选仍需通过稳态波形、漏电、辅核心跳丢失、看门狗和光照阶跃。示范限值为纹波 ≤ 20 Vpp、电容电流 ≤ 20 A RMS、观测窗口无桥臂重叠。另行核对原工况判据，任何一项失败都不推荐修改。
6. 打开 report.html 查看前后波形和决策证据。base.json 可恢复原始设置，trial-*.json 与同号 CSV 对应每一轮，validation 内为复验原始窗口，firmware.diff 只固化两个参数。已有 GCC 或 Clang 时用原工程运行固定系数副本，必须与调参版的全部 100 µs 记录逐帧一致。没有编译器时只复验内置参数版，并明确标出未编译。示波器复测会改变工作台内存中的参数，另存工程可保留结果。

### 用命令行或外部 AI 调试

```powershell
$out = "output\debug-$(Get-Date -Format yyyyMMdd-HHmmss-fff)"
$job = Start-Process -FilePath '.\虚拟电力电子实验室.exe' -WindowStyle Hidden -ArgumentList @(
    '--lab-debug','"示例\双DSP\10-四相BDC欠压.json"',
    '--lab-output',('"'+$out+'"')
) -PassThru -Wait
Get-Content "$out\result.json" -Raw -Encoding UTF8 | ConvertFrom-Json |
    Select-Object verdict,outcome,selected,recommendation,rebuild
```

把工程路径换为批次 result.json，并追加 `--lab-case 3`，可从第三个工况开始调试。也可指定 `--lab-compiler`。参数版和固定系数 C 副本均不连接实机。自主调试不接受外部 C 源码。通过时退出码为 0，未通过为 4，输入或执行错误为 2，文件操作失败为 3。

MCP 客户端先调用 lab_run，取得 run 后调用 `lab_debug(run=run, case=3)`。返回的 steps 记录每个判断和实际读数，outcome 分为 repaired、healthy、hold、error 和 cancelled。使用 validation_run 再调用 `lab_trace(run=validation_run, case=1, window="bus")` 查看稳态窗口。只有 verdict 为 pass 且 outcome 为 repaired 时才使用 recommendation。未指定 run 时使用服务启动参数指定的工程。

## 1　桌面试验

打开「实验 → AI 自动化试验」，选择「并网与漏电保护」，点击「运行试验」，选择结果的上级目录。首次建议使用随软件提供的 6 kW 双 DSP 工程。试验面板在打开时复制当前工程与固件。运行期间可请求在当前工况结束后停止。

选中一行查看判据。选择窗口再点「在示波器复测」，可把这一行的功率与控制参数载入当前工作台并重新求解。操作改变内存中的工程，原工程文件不会自动覆盖。面板可载入清单或编辑 JSON。桌面使用当前工程，即使清单中有 project 路径也不替换工程。如需完整复现其他批次，先打开其 base.json，再载入同目录的 plan.json。

预览表中 * 表示最近有效运行段的母线电压总览峰峰值。无星号的纹波取 bus 窗口里的 bus_ripple_v 峰峰值。故障前的周期功率与故障后的终值分开记录。

## 2　从程序批量执行

以下命令在 EXE 所在目录的 PowerShell 运行。--lab-output 必须是新路径。载入的清单相对自身目录查找工程。重跑时直接把输入换成上一批输出的 plan.json。

```powershell
$app = (Get-Item -LiteralPath '.\虚拟电力电子实验室.exe').FullName
$out = "output\lab-$(Get-Date -Format yyyyMMdd-HHmmss-fff)"
$p = Start-Process -FilePath $app -WindowStyle Hidden -Wait -PassThru -ArgumentList @(
    '--lab-plan','"示例\AI试验\01-并网与保护.json"',
    '--lab-output', ('"'+$out+'"')
)
$p.ExitCode
$r = Get-Content -Raw -Encoding utf8 "$out\result.json" | ConvertFrom-Json
$r.cases | Select-Object name,status,verdict,failures
```

用 `--lab-catalog "示例\双DSP\01-6kW并网.json" --lab-output "catalog.json"` 导出该工程的实有信号、别名、工程单位、参数范围、场景和动作。每个工况也有自己的 catalog.json。目录随相数变化。内置 C 固件直接运行。若需验证自己的双 DSP 固件，在命令行显式传入 `--lab-source "pcs_sequence.h"`，可配合 `--lab-compiler "路径\gcc.exe"`。只加载可信源码，按本机账户权限编译执行。自编源码副本归档在批次根目录，复测必须再次显式指定。清单和 MCP 都不能指定执行文件或源码。

| 清单 | 内容 |
|---|---|
| 01-并网与保护 | 双相并网与漏电两次独立试验 |
| 02-四相欠压复现 | 正常、漏电、附加死区三组，第三项预期偏离正常并网目标 |
| 03-母线电容扫描 | 比较 2200、2720、3300 µF，按合格候选的窗口纹波排序 |
| 04-电流环增益扫描 | 3 个比例增益各做并网和漏电复验，比较上电以来 L1 峰值 |
| 05-四相死区与延时排查 | 三因素各两水平，共八组。比较 BDC 死区 0/220 ns、逆变死区 0/250 ns、延时 0/120 ns |

退出码 0 表示全部通过，4 表示存在未通过项，5 表示有未判定项，2 表示清单或执行错误，3 表示文件读写错误。桌面中止为 cancelled。程序返回 4 仍会写完整报告。每行 status 只说明是否执行完成，verdict 才是验收结论。预期的保护动作可以通过。检查项都成立且有预设目标或明确判据时才能通过。自由工况不附判据时为未判定。即使扫描中有合格候选，只要其中一项失败，整批仍会标为未通过。

## 3　设计清单

```json
{
  "format": "pcs-lab-v1",
  "project": "../双DSP/01-6kW并网.json",
  "cases": [{
    "name": "6 kW 母线纹波",
    "scenario": "dsp_run",
    "duration_ms": 2100,
    "set": {"power.phases": 2, "dsp.kp": 2.2},
    "sweep": {"power.bus_cap_uf": [2200, 2720, 3300]},
    "windows": {
      "bus": {"ms": [1983.3, 2003.3], "probes": ["bus_v","bus_ripple_v","cap_a"]},
      "drive": {"ms": [2003.2, 2003.4], "probes": ["@gates"]}
    },
    "limits": {"bus.bus_ripple_v.pp": [0, 20], "drive.overlap_us": [0, 0]},
    "minimize": "bus.bus_ripple_v.pp"
  }]
}
```

每批展开后最多 48 个工况，彼此从同一原工程开始。set 使用 catalog.json 的参数键和原单位数值。power 为功率级，dsp 为双核和控制，trial 为试验环境。指定 scenario 时采用该场景的预设动作，并追加 events。省略场景时沿用工程场景。用 manual 可自由编排，例如 `"events":[{"ms":20,"action":"on"},{"ms":1800,"action":"leak_on"}]`。动作按 0.1 ms 对齐。

每个工况最多八个窗口，窗口名使用英文字母开头的英文、数字及下划线。每窗可同时采集 1 至 32 个信号。@gates 和 @phases 分别单独展开为全部功率管和全部电池相电流。单个探头支持位号和标准键。窗口的 mode 默认 native，最长 90 ms，保存开关事件。overview 按 0.1 ms 对齐，可覆盖全程。100us_hold 代表整机量仅在总览时刻更新。超长记录不能据此推断门极脉冲。CSV 最后一列是 IINV 采样标记。

limits 对每个键使用闭区间 [下限, 上限]，单侧不限填 null。越界或所需读数不完整都会失效。未知键报告执行错误。除内核的 metrics 和 dsp 字段外，可使用以下键。

| 判据 | 解释 |
|---|---|
| dsp.measured_w、dsp.peak_bridge_a | 周期有功 W、已记录的 L1 峰值 A |
| bus.cap_a.rms、bus.bus_ripple_v.pp | 窗口.标准键.统计量。还支持 low、high、mean、hz 等 |
| drive.qh1_gate.on_us、drive.qh1_gate.rises | 逻辑导通时间 µs、上升沿数 |
| drive.overlap_us、drive.any_drive_us | native 全部驱动中任一互补桥臂重叠、任一管为高的时间并集，单位 µs |
| legs.max_imbalance_pct | native 全相电流各相均值相对总平均值的最大偏差百分比，分母趋零时不判定为合格 |
| timing.leak_to_block_us、timing.leak_to_disable_us | 漏电注入至 DSP 封锁、使能撤销 |
| timing.leak_to_lock_us、timing.leak_to_relay_us | 漏电注入至整机故障锁定、并网触点分断 |

窗口须使用对应名字并接入对应信号。native 的连续量按线性段积分，阶梯信号按左端电平和实际时长加权。电容电流按各段电荷变化计算。总览下电容电流的峰谷与有效值取内核记录的子步极值和平方积分。不可用总览 CSV 的均值复算开关有效值。频率按中值上升穿越估计，非周期或含多种频率的信号不宜用作频率判据。

sweep 一次扫描一个参数。可选 minimize 指定越小越好的量。verify 为同参数的独立复验，结构见 04。只有主试验与复验都通过才能进入 best。存在执行错误时不推荐该组最优项。结果只在当前样本中比较，不代表连续最优、稳定裕量达标或实物验证。

## 4　Python 与 MCP

源码工作区可以直接调用 Python。默认在工程副本运行，不写回源文件。

```python
from sampling.lab import Lab
lab = Lab.open("示例/双DSP/01-6kW并网.json")
lab.set("power.bus_cap_uf", 2720).set("dsp.bdc_dead_ns", 0)
lab.probe("Ldc1", "Ldc2", "Q1", "Q2", "Cdc.current")
lab.run("dsp_run", duration_ms=2100)
window = lab.capture(1983.3, 2003.3)
print(window.measure("Cdc.current", "rms"))
print(lab.trial.r["checks"])
```

可选的本地 MCP 适配器使用 stdio。只需打包的 EXE、scripts/lab_mcp.py 和安装 mcp 1.30.0 的 Python 环境。将客户端的 command 设为 Python 的绝对路径，args 设为脚本绝对路径，可追加 --project 和 --output。默认使用脚本上级目录中的示例双 DSP 工程和 output/AI试验。连接不修改客户端全局设置。

| 工具 | 调用目的 |
|---|---|
| lab_catalog | 按 query、offset、limit 搜索可用测点与参数 |
| lab_run | 接收清单的 cases 数组，在独立目录运行，返回 run 标识和结论 |
| lab_debug | 按固定工程或历史 run 和 case 自主调试并复验，返回修改建议和 validation_run |
| lab_result | 使用 run 和从 1 开始的 case 取测量值、时序与失败项 |
| lab_trace | 使用 run、case、window、offset、count 分页读取原始时序，每页最多 200 行 |

run 标识在当前服务进程内有效，磁盘记录独立保留。每次结果含 report.html、result.json、base.json、plan.json。每个工况有 project.json、run.json、catalog.json 和各窗口 CSV。结果记录软件版本、工程与清单指纹、固件与功率网络指纹，以及各原始文件 SHA-256。
