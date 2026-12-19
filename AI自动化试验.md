# 虚拟电力电子实验室 · AI 自动化试验

当前接口针对直流耦合单相 HERIC、双路 Boost、1 至 4 相同步 Buck/Boost 和双 DSP。桌面、命令行和 Python 共用同一条 C 求解链。所有结论仅适用于给定工程与行为模型。门极为逻辑量，未覆盖实际栅压、寄生、器件损耗与热验证。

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
| lab_result | 使用 run 和从 1 开始的 case 取测量值、时序与失败项 |
| lab_trace | 使用 run、case、window、offset、count 分页读取原始时序，每页最多 200 行 |

run 标识在当前服务进程内有效，磁盘记录独立保留。每次结果含 report.html、result.json、base.json、plan.json。每个工况有 project.json、run.json、catalog.json 和各窗口 CSV。结果记录软件版本、工程与清单指纹、固件与功率网络指纹，以及各原始文件 SHA-256。
