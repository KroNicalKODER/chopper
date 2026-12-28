"""Shared by the bench_* scripts: the Chopper app on screen, and one message to the hosted agent, timed."""
import atexit
import os
import subprocess
import sys
import time
import webbrowser


def show_app():
    """The Chopper app for this run (its scratch folders and port), so the user sees what happens and can approve. Call before
    the agent starts. Returns what closes it."""
    os.environ["CHOPPER_VIEWER_LOCK"] = "false"  # the page is opened by this script, not by the app itself
    app = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def close():
        subprocess.run(["taskkill", "/PID", str(app.pid), "/T", "/F"], capture_output=True)
    atexit.register(close)
    time.sleep(4)
    webbrowser.open(f"http://127.0.0.1:{os.environ['CHOPPER_VIEWER_PORT']}/")
    return close


def turn(agent, message, limit_s=150, wait_user_s=60):
    """(when it was sent, its events), once the agent is done or the time is up. Says when the agent waits for the user, and gives
    up after wait_user_s of that."""
    from chopper.core import usertasks
    seen, start, asked = len(agent.events(0)), time.time(), {}
    agent.send(message)
    while agent.busy and time.time() - start < limit_s:
        waiting = [t for t in usertasks.open_tasks() if t.kind not in usertasks.APP_KINDS and t.state == "pending"]
        for t in waiting:
            if t.id not in asked:
                asked[t.id] = time.time()
                print(f">> waiting for your answer in the Chopper app: {t.reason}", flush=True)
        if any(time.time() - asked[t.id] > wait_user_s for t in waiting):
            print(f">> nobody answered for {wait_user_s} s, stopping", flush=True)
            break
        time.sleep(0.05)
    return start, agent.events(seen)


def about(events):
    """Cost and tools of that turn, as one line."""
    done = next((e for e in events if e.kind == "done"), None)
    calls = [e.tool for e in events if e.kind == "tool_call"]
    return f"${(done.data.get('turn_usd') or 0) if done else 0:.3f} at API prices, {len(calls)} tool calls: {' '.join(calls)}"
