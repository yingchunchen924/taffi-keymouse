"""Usage: python tests/check_frozen_binding.py path/to/app.exe path/to/report.json"""
import json
from pathlib import Path
import subprocess
import sys


def main():
    executable = Path(sys.argv[1]).resolve()
    report_path = Path(sys.argv[2]).resolve()
    target = subprocess.Popen([sys.executable, str(Path(__file__).with_name("native_target.py"))],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8")
    try:
        line = target.stdout.readline()
        if not line:
            raise RuntimeError(target.stderr.read())
        handles = json.loads(line)
        completed = subprocess.run([str(executable), "--diagnose-binding", str(report_path)], timeout=45)
        assert completed.returncode == 0, completed.returncode
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert report["frozen"] is True, report
        assert report["process_identity_ok"] is True, report
        assert report["timezone_dependency"] == "win32timezone", report
        assert report["keypad"]["num0"] == {"vk": 96, "scan": 82, "extended": False}, report
        assert report["keypad"]["num_enter"] == {"vk": 13, "scan": 28, "extended": True}, report
        assert report["keypad"]["divide"] == {"vk": 111, "scan": 53, "extended": True}, report
        assert not report["error"], report
        candidate = next(info for info in report["windows"] if info["hwnd"] == handles["root"])
        assert not candidate["bind_error"], candidate
        assert candidate["created"], candidate
        assert candidate["class"] == "TaffiBackgroundTestTarget", candidate
        print(json.dumps({"status": "passed", "version": report["version"], "frozen": True,
                          "process_identity_ok": True, "test_window_found": True,
                          "keypad_mapping_ok": True,
                          "candidate_count": len(report["windows"])}, ensure_ascii=True))
    finally:
        if target.poll() is None:
            target.stdin.write('{"command":"quit"}\n')
            target.stdin.flush()
            target.wait(timeout=5)


if __name__ == "__main__":
    main()
