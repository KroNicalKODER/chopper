"""Print the command-policy verdict for local installers and harmless commands. Read-only; never runs anything."""
import os

os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.surfaces.terminal.policy import classify

downloads = os.path.expanduser("~/Downloads")
cases = [[os.path.join(downloads, n)] for n in sorted(os.listdir(downloads)) if n.lower().endswith((".exe", ".msi"))]
cases += [["certutil", "-hashfile", "x", "SHA256"], ["python", "--version"], ["notepad.exe"], ["charmap.exe"],
          ["cmd.exe"], [r"C:\Program Files\Audacity\audacity.exe"], ["msiexec", "/i", "x.msi"], ["regedit.exe"]]
for argv in cases:
    v = classify(argv)
    rules = [f["rule"] for f in v["findings"]]
    print(f"{os.path.basename(argv[0]):42} {v['risk']:6} approval={str(v['requires_approval']):5} {rules}")
