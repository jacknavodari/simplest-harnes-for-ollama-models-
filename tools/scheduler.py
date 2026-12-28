"""Local scheduler: recurring prompts stored in .ohp/schedule.json.
The web UI checks due jobs; CLI: 'schedule' lists them."""
import json, os, time, uuid

def _file():
    d = os.path.join(os.getcwd(), ".ohp"); os.makedirs(d, exist_ok=True)
    return os.path.join(d, "schedule.json")

def _load():
    try: return json.load(open(_file(), encoding="utf-8"))
    except Exception: return []

def _save(jobs):
    json.dump(jobs, open(_file(), "w", encoding="utf-8"), indent=1)

@tool(name="schedule_add", description="Schedule a recurring prompt (e.g. every morning summarize this folder). interval_hours: 24 = daily.",
      params={"prompt": {"type": "string", "description": "Prompt to run"},
              "interval_hours": {"type": "number", "description": "Hours between runs"}},
      required=["prompt"])
def tool_sched_add(args):
    jobs = _load()
    job = {"id": uuid.uuid4().hex[:8], "prompt": str(args["prompt"]),
           "interval_hours": float(args.get("interval_hours") or 24),
           "next_run": time.time() + float(args.get("interval_hours") or 24) * 3600}
    jobs.append(job); _save(jobs)
    return f"Scheduled {job['id']}: every {job['interval_hours']}h - {job['prompt']}"

@tool(name="schedule_list", description="List scheduled recurring prompts.", params={})
def tool_sched_list(args):
    jobs = _load()
    if not jobs: return "No scheduled jobs."
    return "\n".join(f"{j['id']}: every {j['interval_hours']}h, next in "
                     f"{max(0,(j['next_run']-time.time())/3600):.1f}h - {j['prompt']}" for j in jobs)

@tool(name="schedule_remove", description="Remove a scheduled job by id.",
      params={"id": {"type": "string", "description": "Job id from schedule_list"}}, required=["id"])
def tool_sched_remove(args):
    jobs = [j for j in _load() if j["id"] != str(args["id"])]
    _save(jobs); return f"Removed. {len(jobs)} job(s) left."
