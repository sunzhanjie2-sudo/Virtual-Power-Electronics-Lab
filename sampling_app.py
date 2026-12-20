"""Desktop entry point for the power and sampling calculator."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys


def run():
    parser=argparse.ArgumentParser(description="虚拟电力电子实验室")
    parser.add_argument("--ui-smoke",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--smoke-images",action="store_true",help=argparse.SUPPRESS)
    parser.add_argument("--smoke-pwr", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--simulate-controller", type=Path, metavar="PROJECT", help="运行工程中的数字控制闭环")
    parser.add_argument("--controller-output", type=Path, metavar="RESULT", help="将指标、波形和逐次事件写入 JSON")
    parser.add_argument("--controller-c99", type=Path, metavar="ZIP", help="导出 C99 电流环和逐拍回放数据")
    parser.add_argument("--simulate-c", type=Path, metavar="PROJECT", help="让编译后的 C 控制器驱动单相 PCS 功率级")
    parser.add_argument("--c-source", type=Path, metavar="FILE.c", help="本次使用的自定义 C 电流环源码")
    parser.add_argument("--c-compiler", type=Path, metavar="GCC", help="编译自定义源码的 GCC 或 Clang")
    parser.add_argument("--sil-settings", type=Path, metavar="ENV.json", help="覆盖本次 C 闭环的环境设置")
    parser.add_argument("--run-study",type=Path,metavar="PLAN",help="按 JSON 清单运行控制、主功率、环路扫频或磁件拟合工况")
    parser.add_argument("--study-output",type=Path,metavar="RESULT",help="将各工况及来源指纹输出为 JSON")
    parser.add_argument("--export-circuit", type=Path, nargs=2, metavar=("PROJECT","OUTPUT"),
                        help="从工程生成并验证主功率电路，输出 .json 连接表或 .cir 仿真网表")
    parser.add_argument("--lab-debug", type=Path, help="自主调试指定的并网工程，或配合 --lab-case 读取试验 result.json")
    parser.add_argument("--lab-case", type=int, help="复现已有批次的工况序号，从 1 开始")
    parser.add_argument("--lab-plan", type=Path, help="运行双 DSP 自动化试验清单")
    parser.add_argument("--lab-catalog", type=Path, help="列出工程的实际测点、参数和工况")
    parser.add_argument("--lab-output", type=Path, help="新建试验目录或目录清单 JSON")
    parser.add_argument("--lab-source", type=Path, help="明确指定本次可信双 DSP 固件头文件")
    parser.add_argument("--lab-compiler", type=Path, help="编译可信自编固件的 GCC 或 Clang")
    parser.add_argument("--net-run", help="通用开关网络 JSON、PCS 工程或内置算例名")
    parser.add_argument("--net-output", type=Path, help="新的网络试验结果目录")
    parser.add_argument("--net-check", action="store_true", help="最大步长减半后交叉核对")
    parser.add_argument("--net-source", type=Path, help="本次明确指定的可信 network_control.h")
    args=parser.parse_args()
    if any(v for k,v in vars(args).items() if k.startswith("net_")):
        if not args.net_run or not args.net_output or any(v for k,v in vars(args).items() if not k.startswith("net_")):
            parser.error("通用开关网络请单独指定 --net-run 和 --net-output。")
        from sampling import network
        return network.cli(args)
    if any(v is not None for k,v in vars(args).items() if k.startswith("lab_")):
        if args.lab_debug or args.lab_case is not None:
            if not args.lab_debug or not args.lab_output or any(
                v for k,v in vars(args).items() if k not in ("lab_debug","lab_case","lab_output","lab_compiler")
            ):
                parser.error("请指定 --lab-debug 和 --lab-output，支持 --lab-case 与 --lab-compiler。")
            from sampling.lab_debug import cli as debug_cli
            return debug_cli(args.lab_debug,args.lab_output,args.lab_case,args.lab_compiler)
        if (not args.lab_output or bool(args.lab_plan)==bool(args.lab_catalog)
                or any(v for k,v in vars(args).items() if not k.startswith("lab_"))
                or (args.lab_source and not args.lab_plan) or (args.lab_compiler and not args.lab_source)):
            parser.error("请选择 --lab-plan 或 --lab-catalog，指定 --lab-output。")
        from sampling.lab_batch import cli
        return cli(args.lab_plan,args.lab_catalog,args.lab_output,args.lab_source,args.lab_compiler)
    if args.export_circuit:
        from sampling import circuit, power_spice, project
        src, dst = args.export_circuit
        if any(v for k,v in vars(args).items() if k != "export_circuit"):
            parser.error("--export-circuit 须单独使用。")
        if src.resolve() == dst.resolve():
            parser.error("输出文件不得覆盖源工程。")
        try:
            data = project.read(src)
            net = circuit.from_project(data)
            power_spice.export_network(power_spice.compiled_network(net), dst, data=data)
        except (OSError, ArithmeticError, ValueError) as exc:
            if sys.stderr is not None:
                print(str(exc),file=sys.stderr)
            return 2
        return 0
    src, dest, bundle = args.simulate_controller, args.controller_output, args.controller_c99
    if any((args.simulate_c, args.c_source, args.c_compiler, args.sil_settings)):
        if not args.simulate_c or not dest or any((src,bundle,args.run_study,args.study_output,args.ui_smoke)):
            parser.error("C 闭环需要 --simulate-c 工程及 --controller-output 结果。")
        for source in (args.simulate_c, args.c_source, args.sil_settings, args.c_compiler):
            if source and (source.resolve() == dest.resolve() or source.exists() and dest.exists() and source.samefile(dest)):
                parser.error("仿真结果须使用与输入不同的路径。")
        import json
        from sampling import controller_sil, project
        try:
            env = json.loads(args.sil_settings.read_text(encoding="utf-8-sig")) if args.sil_settings else None
            result = controller_sil.run(project.read(args.simulate_c), env, source=args.c_source, compiler=args.c_compiler)
            output = controller_sil.payload(result)
        except (ArithmeticError, OSError, ValueError) as exc:
            output = {"format":"pcs-c-controller-sil", "version":1, "status":"error", "reason":str(exc)}
        try:
            project.write_json(dest,output,compact=True)
        except (ValueError,OSError) as exc:
            if sys.stderr is not None: print(str(exc),file=sys.stderr)
            return 3
        return 0 if output["status"]=="ok" else 2
    if args.run_study or args.study_output:
        if not (args.run_study and args.study_output) or any((src,dest,bundle,args.ui_smoke)):
            parser.error("--run-study 和 --study-output 须配套单独使用。")
        from sampling.study_batch import execute
        try:
            return execute(args.run_study,args.study_output)
        except (OSError,ValueError) as exc:
            if sys.stderr is not None: print(str(exc), file=sys.stderr)
            return 2
    if any((src, dest, bundle)):
        if not src or not (dest or bundle):
            parser.error("闭环批处理需要 --simulate-controller 和至少一种输出文件。")
        paths = [p for p in (src, dest, bundle) if p is not None]
        for i, path in enumerate(paths):
            for other in paths[:i]:
                if path.resolve() == other.resolve() or (path.exists() and other.exists() and path.samefile(other)):
                    parser.error("工程、仿真结果和 C99 回放包须使用不同路径。")
        if bundle and bundle.suffix.lower() != ".zip":
            parser.error("C99 回放包需要使用 .zip 扩展名。")
        from sampling import digital_control, project
        try:
            data = project.read(src)
            run_data = digital_control.simulate(data, capture_vectors=bundle is not None)
        except (ArithmeticError, ValueError, OSError) as exc:
            payload = {"status": "error", "reason": str(exc)}
        else:
            if bundle:
                from sampling.controller_c99 import write_bundle
                try:
                    write_bundle(bundle, data, run_data)
                except (OSError, ValueError) as exc:
                    if sys.stderr is not None:
                        print(f"无法导出 C99 回放包。{exc}", file=sys.stderr)
                    return 3
                del run_data["replay"]
            payload = {"status": "ok"}
            if dest:
                events = run_data.pop("events")
                payload.update(run_data, event_columns=digital_control.EVENT_COLUMNS,
                               events=[digital_control.event_row(event) for event in events])
        try:
            if dest:
                project.write_json(dest, {"format": "pcs-controller-sil", "version": 1, **payload}, compact=True)
            elif payload["status"] == "error" and sys.stderr is not None:
                print(payload["reason"], file=sys.stderr)
        except OSError as exc:
            if sys.stderr is not None:
                print(f"无法写入控制器结果 {dest}。{exc}", file=sys.stderr)
            return 3
        return 0 if payload["status"] == "ok" else 2
    if sys.platform=="win32":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError,OSError):
            pass
    import tkinter as tk
    from tkinter import messagebox
    root=tk.Tk()
    try:
        from sampling.workbench import Workbench
        workbench=Workbench(root, remember_font=not args.ui_smoke)
        workbench.open_bench()
        if args.ui_smoke:
            from sampling.smoke import execute
            return execute(workbench,args.ui_smoke,args.smoke_images,pwr=args.smoke_pwr)
        root.report_callback_exception=lambda _t,exc,_tb: messagebox.showerror("操作失败",str(exc),parent=root)
        root.mainloop()
    except Exception as exc:
        if args.ui_smoke:
            import traceback
            args.ui_smoke.parent.mkdir(parents=True,exist_ok=True)
            args.ui_smoke.write_text(traceback.format_exc(),encoding="utf-8")
            return 1
        messagebox.showerror("虚拟电力电子实验室",str(exc),parent=root)
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(run())
