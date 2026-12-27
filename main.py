"""Entrypoint for the prediction market paper-trading bot (predicted.gg agent
oxygen-predict-03), entered in the make.fun bounty.

With no arguments (grader sandbox: no network, no secrets) it copies
PREDICTED.json to /output/PREDICTED.json. Live commands:
  python3 main.py status|monitor|predict-enter|perps-enter|
                  predict-supplement|perps-supplement
Live runs need PREDICTED_API_KEY in the environment; the key is never
committed. Every race order is tagged mf1.<commit8>.<n> where commit8
is this repository's commit prefix, read from tagging.json in
BOT_STATE_DIR (embedding it in code would change the commit).
"""
import os
import shutil
import sys


def copy_bind_file():
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "PREDICTED.json")
    os.makedirs("/output", exist_ok=True)
    shutil.copyfile(src, "/output/PREDICTED.json")
    print("copied PREDICTED.json to /output/PREDICTED.json")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        copy_bind_file()
    else:
        sys.argv = [sys.argv[0]] + sys.argv[1:]
        import strategy
        cmd = sys.argv[1]
        {"predict-enter": strategy.predict_enter,
          "perps-enter": strategy.perps_enter,
          "status": strategy.status, "monitor": strategy.monitor,
          "predict-supplement": strategy.predict_supplement,
          "perps-supplement": strategy.perps_supplement}[cmd]()
