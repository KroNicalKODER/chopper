"""Viewer config. Env-var driven, matching core/paths.py."""
import os

HOST = os.environ.get("CHOPPER_VIEWER_HOST", "127.0.0.1")
PORT = int(os.environ.get("CHOPPER_VIEWER_PORT", "8765"))
LOCK = os.environ.get("CHOPPER_VIEWER_LOCK", "true").lower() != "false"  # only a browser the app opened may use the page (lock.py); probes switch it off
LOCK_KEY_S = float(os.environ.get("CHOPPER_VIEWER_LOCK_KEY_S", "60"))  # how long the one-time key in the address works
FPS = float(os.environ.get("CHOPPER_VIEWER_FPS", "4"))
STILL_FPS = float(os.environ.get("CHOPPER_VIEWER_STILL_FPS", "1"))  # looks at a desktop where nothing has moved for STILL_AFTER_S
STILL_AFTER_S = float(os.environ.get("CHOPPER_VIEWER_STILL_AFTER_S", "3"))
JPEG_QUALITY = int(os.environ.get("CHOPPER_VIEWER_JPEG_QUALITY", "70"))
MAX_WIDTH = int(os.environ.get("CHOPPER_VIEWER_MAX_WIDTH", "1600"))
CROP_MARGIN = int(os.environ.get("CHOPPER_VIEWER_CROP_MARGIN", "24"))  # px around the apps; -1 = whole desktop
AGAIN_S = float(os.environ.get("CHOPPER_VIEWER_AGAIN_S", "0.2"))  # after a new picture with no other behind it
IDLE_STOP_S = float(os.environ.get("CHOPPER_VIEWER_IDLE_STOP_S", "15"))
EMPTY_EXIT_S = float(os.environ.get("CHOPPER_VIEWER_EMPTY_EXIT_S", "20"))
LET_GO_S = float(os.environ.get("CHOPPER_VIEWER_LET_GO_S", "3"))  # after a capture ended by itself, before the next one
DESKTOP_PREFIX = os.environ.get("CHOPPER_VIEWER_DESKTOP_PREFIX", "Chopper_")
RUNS_LIMIT = int(os.environ.get("CHOPPER_VIEWER_RUNS_LIMIT", "12"))
BROWSER_STALE_S = float(os.environ.get("CHOPPER_VIEWER_BROWSER_STALE_S", "5"))
BROWSER_BUSY_S = float(os.environ.get("CHOPPER_VIEWER_BROWSER_BUSY_S", "120"))  # a busy page keeps its last picture this long
PUSH_LOOK_S = float(os.environ.get("CHOPPER_VIEWER_PUSH_LOOK_S", "30"))  # look at everything, in case a change was not told
PUSH_GATHER_S = float(os.environ.get("CHOPPER_VIEWER_PUSH_GATHER_S", "0.05"))
PUSH_QUEUE = int(os.environ.get("CHOPPER_VIEWER_PUSH_QUEUE", "500"))  # messages a page may fall behind
PUSH_BEAT_S = float(os.environ.get("CHOPPER_VIEWER_PUSH_BEAT_S", "15"))  # an empty line, to notice a closed page
UNTOLD_S = float(os.environ.get("CHOPPER_VIEWER_UNTOLD_S", "3600"))  # an answer the agent has not picked up is shown this long
DECIDED_S = float(os.environ.get("CHOPPER_VIEWER_DECIDED_S", "60"))  # how long the page can still learn how a task ended
DESKTOP_FRESH_S = float(os.environ.get("CHOPPER_VIEWER_DESKTOP_FRESH_S", "3"))
CHAT_MAX_CHARS = int(os.environ.get("CHOPPER_VIEWER_CHAT_MAX_CHARS", "8000"))
DEMO_CONFIG = os.environ.get("CHOPPER_DEMO_CONFIG", "")  # set by `python -m chopper.demo`: shows the demo bar
DEMO_ROWS = [r.strip() for r in os.environ.get("CHOPPER_DEMO_ROWS", "Acme Corp,Globex,Stark Industries,Wonka Foods").split(",") if r.strip()]
TASK_NOTIFY_S = float(os.environ.get("CHOPPER_VIEWER_TASK_NOTIFY_S", "1"))  # after an error while telling an agent about a finished task
AGENTS_LIMIT = int(os.environ.get("CHOPPER_VIEWER_AGENTS_LIMIT", "30"))  # background agents listed in the Agents panel
JOBS_LIMIT = int(os.environ.get("CHOPPER_VIEWER_JOBS_LIMIT", "15"))  # agents' jobs on the run board
AGENT_EVENTS = int(os.environ.get("CHOPPER_VIEWER_AGENT_EVENTS", "12"))  # recent steps shown per agent
SIGNIN_URL = os.environ.get("CHOPPER_VIEWER_SIGNIN_URL", "https://accounts.google.com/")  # opened by "Sign in"
FILES_SHOWN = int(os.environ.get("CHOPPER_VIEWER_FILES_SHOWN", "8"))  # saved text files listed in the Chops view
QUIT_WAIT_S = float(os.environ.get("CHOPPER_VIEWER_QUIT_WAIT_S", "20"))  # --quit: before what still runs is ended
HANDOVER_S = float(os.environ.get("CHOPPER_VIEWER_HANDOVER_S", "30"))  # a finished job's window may change hands this long before it counts as gone
TITLE_MAX = int(os.environ.get("CHOPPER_VIEWER_TITLE_MAX", "120"))  # the name the user gives a saved Chop
