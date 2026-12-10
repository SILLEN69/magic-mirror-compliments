"""Choose among models actually listed by the signed-in Codex installation."""
import json
import re
from pathlib import Path

BASE="gpt-6.1-sol"


def available_models():
    try:
        raw=json.loads((Path.home()/".codex/models_cache.json").read_text())
        models=[m["slug"] for m in raw.get("models",[]) if m.get("visibility")=="list" and m.get("slug") in (BASE,"gpt-6-astra","gpt-6-sol","gpt-6-luna")]
        return models or [BASE]
    except (OSError,ValueError,KeyError):
        return [BASE]


def choose(worker, kind, payload):
    models=available_models()
    if kind=="summary":
        return {"model":BASE,"reasoning":"low","reason":"Kort samtalsminne"},{}
    context=payload.get("task") or payload.get("turns",[])
    latest=next((t.get('text','') for t in reversed(payload.get('turns',[])) if t.get('role')=='user'),'')
    simple_question=kind=='assistant' and len(latest)<240 and re.match(r'^\s*(?:vad|hur|varför|varfor|what|how|why|vem|who|när|nar|when)\b',latest,re.I)
    complex_request=re.search(r'\b(?:bevisa|analysera|research|arkitektur|architecture|djup|deep|jämför|jamfor|bygg|build|stäng|stang|tänd|tand|släck|slack)\b',latest,re.I)
    if simple_question and not complex_request:
        current=bool(re.search(r'\b(?:nu|idag|imorgon|senaste|latest|current|väder|vader|temperatur|pris|kostar|online|webben|internet)\b',latest,re.I))
        return {'model':BASE,'reasoning':'medium','reason':'Kort allmän fråga','category':'information','needs_current_data':current},{}
    if kind=='assistant' and re.match(r'^\s*(?:kan du\s+)?(?:visualisera|visualize|rita|draw|visa (?:en|ett) (?:diagram|animation|illustration))\b',latest,re.I) and len(latest)<400 and not re.search(r'\b(?:sök|research|bygg|build|ändra|change)\b',latest,re.I):
        return {'model':BASE,'reasoning':'medium','reason':'Direkt visualisering','category':'visual','needs_current_data':False,'single_visual':True},{}
    prompt="""Choose the Codex model for a personal assistant's actual task. Quality is the priority;
do not choose a weak model merely to save allowance. Everyday lookups, device controls,
ordinary explanations and focused code work usually fit gpt-6.1-sol with medium effort.
Complex synthesis, difficult reasoning, deep research, ambiguous diagnosis or broad
architecture work may merit gpt-6-astra with high effort when listed. Larger builds
can use gpt-6.1-sol high or gpt-6-astra high. Choose only a listed model and medium/high
effort (low is allowed only for genuinely trivial tasks). Do not use tools or search.
Return kind=final, tool='', text='', arguments_json containing:
{"model":"listed model id","reasoning":"low|medium|high","reason":"brief public Swedish task-based reason", "category":"information|reasoning|action|visual|build","needs_current_data":true}.
Category describes the user's intended outcome, not a tool name. A visualization
must actually appear on the mirror; a build must start a durable job. Current
weather, schedules and explicit online lookups need current data. Stable explanations
do not. Do not classify a general public question as home automation merely because
the assistant is a smart mirror.
AVAILABLE MODELS: """+json.dumps(models)+"\nTASK KIND: "+kind+"\nTASK CONTEXT: "+json.dumps(context,ensure_ascii=False)[-7000:]
    decision,usage=worker.infer(prompt,timeout=35,reasoning="low",model=BASE)
    try:
        route=json.loads(decision.get("arguments_json","{}"))
    except ValueError:
        route={}
    if route.get("model") not in models or route.get("reasoning") not in ("low","medium","high"):
        route={"model":BASE,"reasoning":"medium","reason":"Allmän assistentuppgift"}
    route["reason"]=str(route.get("reason",""))[:180]
    if route.get("category") not in ("information","reasoning","action","visual","build"):
        route["category"]="reasoning"
    route["needs_current_data"]=bool(route.get("needs_current_data",False))
    return route,usage


def add_usage(total, usage, model):
    total["requests"]=total.get("requests",0)+1
    entry=total.setdefault("models",{}).setdefault(model,{"requests":0})
    entry["requests"]+=1
    for key in ("input_tokens","output_tokens","cached_input_tokens","reasoning_output_tokens"):
        value=usage.get(key,0)
        total[key]=total.get(key,0)+value
        entry[key]=entry.get(key,0)+value
