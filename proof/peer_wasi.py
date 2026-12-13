"""Isolated verifier child. No Matrix or signing credentials in this process."""
import hashlib
import json
from pathlib import Path
import sys
import wasmtime as w

ROOT = Path(__file__).resolve().parents[1] / "state" / "pywasi"
DIGEST = "dd076791fb6d1286a5dfe105852dfb3367e10562de68ca0a618e615625cdf636"
DRIVER = """
import sys, json
source, name, args = json.loads(sys.argv[1])
module = {"__name__":"solution"}
exec(compile(source, "solution.py", "exec"), module)
answer = module[name](*args)
print(json.dumps(answer, allow_nan=False, ensure_ascii=True, separators=(",",":")))
"""


def runner():
    wasm = (ROOT / "python.wasm").read_bytes()
    if hashlib.sha256(wasm).hexdigest() != DIGEST:
        raise RuntimeError("Unexpected WASI runtime")
    cfg = w.Config()
    cfg.consume_fuel = True
    cfg.cranelift_opt_level = "none"
    engine = w.Engine(cfg)
    module = w.Module(engine, wasm)
    linker = w.Linker(engine)
    linker.define_wasi()

    def evaluate(source, name, args):
        # A fresh instance for each input. Neither the oracle nor the other version
        # of the code is an argument or a file in the guest.
        output = bytearray()

        def collect(data):
            if len(output) <= 1024:
                output.extend(data[:1025])
            return len(data)

        with w.Store(engine) as store:
            store.set_fuel(2_500_000_000)
            store.set_limits(memory_size=96 * 1024 * 1024, instances=1)
            wasi = w.WasiConfig()
            wasi.preopen_dir(str(ROOT / "lib"), "/lib", fs_mutable=False)
            wasi.env = [("PYTHONHOME", "/"), ("PYTHONPATH", "/lib/python3.15")]
            wasi.argv = ["python", "-B", "-S", "-P", "-c", DRIVER, json.dumps([source,name,args])]
            wasi.stdout_custom = collect
            store.set_wasi(wasi)
            try:
                linker.instantiate(store, module).exports(store)["_start"](store)
            except w.ExitTrap as exc:
                if exc.code != 0:
                    raise ValueError("Guest error") from None
        if not output or len(output) > 1024:
            raise ValueError("Missing or excessive output")
        return json.loads(output.decode("utf-8"))

    return evaluate


def evaluate_job(job, run):
    results = []
    for source in job["versions"]:
        row = []
        for args in job["inputs"]:
            first = run(source, job["function"], args)
            again = run(source, job["function"], args)
            if json.dumps(first, sort_keys=True) != json.dumps(again, sort_keys=True):
                raise ValueError("Non-reproducible output")
            row.append(first)
        results.append(row)
    print(json.dumps(results, allow_nan=False))


if __name__ == "__main__":
    job = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    run = runner()
    try:
        evaluate_job(job, run)
    except (ValueError, TypeError, RecursionError, w.Trap):
        sys.exit(3)
