"""Runs in the existing HA SSH add-on; Supervisor authentication stays there.

The owner authorized all discovered HA entities and registered services.
Supervisor authentication stays inside HA; no model-provided URL or template runs.
"""
import json
import os
import platform
import queue
import re
import sys
from pathlib import Path
import time
import threading
from concurrent.futures import ThreadPoolExecutor
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

PI = os.environ.get("MIRROR_BASE_URL", "http://raspberrypi.local:8080").rstrip("/") + "/MMM-MirrorConversation/home/poll"
API = "http://supervisor/core/api/"
TOKEN = os.environ["SUPERVISOR_TOKEN"]
LEDGER = Path("/config/mirror-home-results.json")
BLINDS = {'switch.rollerblind_bed_closed':'Rullgardin 1','switch.rollerblind_bed_2_closed':'Rullgardin 2'}
# Verified lamp outlets. Other switches remain separate from room lighting.
LIGHT_SWITCHES = frozenset(('switch.bibliotek_vagg','switch.hall','switch.matsal_fonster',
    'switch.vardagsrum_soffa','switch.biblioteket_schatull','switch.exempel_kontor',
    'switch.vardagsrum_fonster','switch.bibliotek_soffa','switch.kok',
    'switch.matsal_hornfonster'))


def request(url, data=None, authenticated=False, timeout=8):
    headers = {"Content-Type": "application/json"}
    if authenticated:
        headers["Authorization"] = "Bearer " + TOKEN
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read(2_000_000))


def ha(path, data=None):
    return request(API + path, data, True)


def norm(text):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", str(text).lower()) if not unicodedata.combining(c)).replace("_", " ").split())


def public_data(value):
    """Strip credentials and credential-bearing URLs from HA metadata/results."""
    if isinstance(value, dict):
        return {key:public_data(item) for key,item in value.items()
                if not re.search(r"token|password|secret|authorization|api_key|access_key|entity_picture|stream_source|webhook", str(key), re.I)}
    if isinstance(value, list):return [public_data(item) for item in value]
    if isinstance(value, str):
        if TOKEN and TOKEN in value:return "[redacted]"
        if re.search(r"https?://[^\s]*[?@]", value, re.I):return "[private URL omitted]"
    return value


class Home:
    def __init__(self):
        self.states = []
        self.sonos = set()
        self.areas = {}
        self.metadata_at = 0
        self.favorites = []
        self.favorites_at = 0
        self.states_at = 0
        self.events_online = False
        self.host_previous_cpu = None
        self.host_board = self.detect_host_board()
        self.guard = threading.RLock()
        threading.Thread(target=self.events, daemon=True, name="mirror-ha-state-events").start()

    @staticmethod
    def detect_host_board():
        for name in ("/proc/device-tree/model", "/sys/firmware/devicetree/base/model",
                     "/sys/devices/virtual/dmi/id/product_name"):
            try:
                with Path(name).open("rb") as stream:
                    model = stream.read(180).decode("utf-8", "replace").strip("\0\n ")
                if model:
                    return model
            except OSError:
                continue
        try:
            for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
                key, _, value = line.partition(":")
                if key.strip() in ("Model", "model name") and value.strip():
                    return value.strip()[:160]
        except OSError:
            pass
        return None

    def host_metrics(self):
        """Bounded resource readings only; no environment, config, or process data."""
        with Path("/proc/stat").open() as source:
            cpu = [int(n) for n in source.readline().split()[1:9]]
            count = sum(bool(re.match(r"^cpu[0-9]+\s", line)) for line in source)
        previous, self.host_previous_cpu = self.host_previous_cpu, cpu
        used = None
        if previous is not None:
            delta = [current - old for current, old in zip(cpu, previous)]
            if len(delta) >= 5 and sum(delta) > 0:
                used = round(max(0, min(100, 100 * (1 - (delta[3] + delta[4]) / sum(delta)))), 1)
        memory = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, value = line.partition(":")
            if key in ("MemTotal", "MemAvailable"):
                memory[key] = round(int(value.split()[0]) / 1024)
        return {"board": self.host_board, "architecture": platform.machine(),
                "cpu_count": count or os.cpu_count(), "cpu_used_percent": used,
                "memory_total_mib": memory.get("MemTotal"), "memory_available_mib": memory.get("MemAvailable"),
                "sample_at": datetime.now(timezone.utc).isoformat(),
                "scope": "Linux kernel view from the Home Assistant app; a VM reports its assigned resources."}

    def refresh(self, force=False):
        if time.time() - self.metadata_at > 300:
            # Fixed trusted template only; no model-provided Jinja is evaluated.
            template = "{% set ns = namespace(areas={}) %}{% for s in states %}{% set ns.areas = dict(ns.areas, **{s.entity_id: area_name(s.entity_id)}) %}{% endfor %}{{ {'sonos': integration_entities('sonos'), 'areas': ns.areas} | to_json }}"
            try:
                req = urllib.request.Request(API + "template", data=json.dumps({"template": template}).encode(), headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=8) as response:
                    data = json.loads(response.read())
                self.sonos = set(data.get("sonos", []))
                self.areas = data.get("areas", {})
                self.metadata_at = time.time()
            except Exception:
                # Fail closed for media control if integration discovery is unavailable.
                self.sonos = set()
                self.metadata_at = time.time() - 270
        if force or time.time() - self.states_at > 60:
            states = ha("states")
            with self.guard:
                self.states = [s for s in states if self.allowed(s["entity_id"])]
                self.states_at = time.time()

    def allowed(self, identifier):
        return isinstance(identifier, str) and bool(re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", identifier))

    def legacy_entity(self, identifier):
        return identifier in BLINDS or identifier in LIGHT_SWITCHES or identifier.split(".")[0] in ("light", "scene", "calendar", "weather") or identifier in self.sonos and identifier.startswith("media_player.")

    def events(self):
        delay = 1
        while True:
            try:
                req = urllib.request.Request(API + "stream?restrict=state_changed", headers={"Authorization": "Bearer " + TOKEN, "Accept": "text/event-stream"})
                with urllib.request.urlopen(req, timeout=60) as response:
                    self.events_online = True
                    delay = 1
                    for raw in response:
                        if len(raw) > 1_000_000 or not raw.startswith(b"data:"):
                            continue
                        try:
                            event = json.loads(raw[5:])
                        except ValueError:
                            continue
                        state = event.get("data", {}).get("new_state")
                        if state and self.allowed(state.get("entity_id", "")):
                            with self.guard:
                                self.states = [s for s in self.states if s["entity_id"] != state["entity_id"]] + [state]
            except Exception:
                self.events_online = False
                time.sleep(delay)
                delay = min(30, delay * 2)

    def catalog(self, refresh_favorites=True):
        entries = []
        for s in self.states:
            if not self.legacy_entity(s["entity_id"]):continue
            attrs = s.get("attributes", {})
            entry = {"entity_id": s["entity_id"], "name": attrs.get("friendly_name", s["entity_id"]),
                     "area": self.areas.get(s["entity_id"]), "state": s["state"]}
            if s['entity_id'] in BLINDS:entry.update(name=BLINDS[s['entity_id']],role='blind',down_operation='on',up_operation='off')
            elif s['entity_id'].startswith('light.') or s['entity_id'] in LIGHT_SWITCHES:entry['role']='light'
            for key in ("brightness", "supported_features", "volume_level", "group_members", "source_list", "source", "media_title", "media_artist"):
                if key in attrs:
                    entry[key] = attrs[key]
            entries.append(entry)
        if refresh_favorites and time.time() - self.favorites_at > (300 if self.favorites else 30):
            try:
                self.favorites = request(PI.replace("/poll", "/favorites")).get("favorites", [])
            except Exception:
                self.favorites = []
            self.favorites_at = time.time()
        return public_data({"capabilities": ["strict_entity_selection_v1", "full_home_assistant_v1", "independent_home_heartbeat_v2"], "entities": entries, "favorites": self.favorites, "all_entity_count":len(self.states), "domains":sorted({s['entity_id'].split('.')[0] for s in self.states}), "event_stream_connected": self.events_online, "retrieved_at": datetime.now(timezone.utc).isoformat()})

    def full_access(self, args):
        operation = args.get("operation")
        domain, service = args.get("domain", ""), args.get("service", "")
        if domain and not re.fullmatch(r"[a-z0-9_]+", domain):raise ValueError("Invalid domain")
        ids = args.get("entity_ids", [])
        if not isinstance(ids, list) or len(ids)>100 or any(not self.allowed(item) for item in ids):
            raise ValueError("Expected up to 100 exact entity IDs")
        known = {s['entity_id']:s for s in self.states}
        if any(identifier not in known for identifier in ids):raise ValueError("Discover actual entities before selecting them")
        if operation in ("entities", "state"):
            if operation == "state":
                if not ids:raise ValueError("Select exact entity IDs to read")
                states = [ha("states/"+identifier) for identifier in ids]
                return {"status":"success", "entities":public_data(states)}
            query=norm(args.get('query',''))
            matches=[s for s in self.states if (not domain or s['entity_id'].startswith(domain+'.')) and
                     (not query or query in norm(' '.join((s['entity_id'],s.get('attributes',{}).get('friendly_name',''),self.areas.get(s['entity_id']) or ''))))]
            offset=args.get('offset',0)
            if type(offset) is not int or not 0<=offset<=100000:raise ValueError('Invalid discovery offset')
            entries=[{'entity_id':s['entity_id'],'name':s.get('attributes',{}).get('friendly_name',s['entity_id']),
                      'area':self.areas.get(s['entity_id']), 'state':s['state']} for s in matches[offset:offset+100]]
            return {'status':'success','entities':public_data(entries),'total':len(matches),
                    'next_offset':offset+100 if offset+100<len(matches) else None}
        if operation not in ('services','call_service'):raise ValueError('Unsupported Home Assistant action')
        registry=ha('services')
        domains={item['domain']:item.get('services',{}) for item in registry}
        if operation=='services':
            if not domain:return {'status':'success','domains':{key:sorted(value) for key,value in domains.items()}}
            if domain not in domains:raise ValueError('No such discovered service domain')
            services=domains[domain]
            if service:
                if service not in services:raise ValueError('No such registered service')
                services={service:services[service]}
            return {'status':'success','domain':domain,'services':public_data(services)}
        if not re.fullmatch(r'[a-z0-9_]+',service) or service not in domains.get(domain,{}):
            raise ValueError('Discover an actual registered service before calling it')
        extra=json.loads(args.get('data_json') or '{}')
        if not isinstance(extra,dict) or 'entity_id' in extra:raise ValueError('Service data must be an object; use entity_ids for targets')
        if ids:extra['entity_id']=ids
        spec=domains[domain][service]
        response_spec=spec.get('response') or {}
        response=bool(args.get('return_response')) or isinstance(response_spec,dict) and response_spec.get('optional') is False
        try:
            result=ha('services/'+domain+'/'+service+('?return_response' if response else ''),extra)
        except urllib.error.HTTPError as error:
            if error.code < 500:
                raise
            return {'status':'uncertain','error':'Home Assistant did not confirm the service outcome; inspect state before retrying.'}
        except (OSError, ValueError):
            return {'status':'uncertain','error':'Home Assistant did not confirm the service outcome; inspect state before retrying.'}
        # A successful service request may start a long-running physical action.
        try:
            self.refresh(True)
            observed=public_data([s for s in self.states if s['entity_id'] in ids])
        except (OSError, ValueError):
            observed=[]
        expected={'turn_on':'on','turn_off':'off'}.get(service)
        confirmed=bool(ids) and expected is not None and domain in ('switch','light','input_boolean') and len(observed)==len(ids) and all(s['state']==expected for s in observed)
        return {'status':'success' if confirmed else 'submitted','accepted':True,'verified':confirmed,
                'domain':domain,'service':service,'observed':observed,'result':public_data(result),
                'message':'Requested entity states verified in HA.' if confirmed else 'Service accepted by Home Assistant; physical completion is not confirmed.'}

    @staticmethod
    def exact_entity(candidates, target):
        # A caller-supplied strict flag never reaches aliases, rooms or "all".
        if not isinstance(target, str):
            raise ValueError("Strict target must be one exact entity ID")
        matches = [state for state in candidates if state["entity_id"] == target]
        if len(matches) != 1:
            raise ValueError("Strict target must match one permitted entity ID")
        return matches

    def resolve(self, domain, target, all_allowed=False, target_kind='auto', strict_entity_id=False):
        candidates = [s for s in self.states if s["entity_id"].startswith(domain + ".") or domain=='light' and s['entity_id'] in LIGHT_SWITCHES]
        if strict_entity_id:
            return self.exact_entity(candidates, target)
        if all_allowed and norm(target) in ("all", "alla", "all lights", "alla lampor"):
            return candidates
        if not target:
            playing = [s for s in candidates if s["state"] == "playing"]
            if len(playing) == 1:
                return playing
            if len(candidates) == 1:
                return candidates
            raise ValueError("Which room or device?")
        def room_key(text):
            value=norm(text)
            if value.endswith('mmet'):return value[:-3]
            return value[:-2] if value.endswith(('et','en')) else value
        room=[s for s in candidates if self.areas.get(s['entity_id']) and room_key(self.areas[s['entity_id']])==room_key(target)]
        # A room containing a similarly named lamp still means the entire room.
        if room and (target_kind=='room' or all_allowed and target_kind!='device' and not target.startswith(domain+'.')):return room
        if target_kind=='room':raise ValueError('No real room matches that target')
        exact = [s for s in candidates if norm(target) in (norm(s["entity_id"]), norm(s.get("attributes", {}).get("friendly_name", "")))]
        if exact:
            return exact
        room = [s for s in candidates if norm(self.areas.get(s["entity_id"]) or "") == norm(target)]
        if room and (all_allowed or len(room) == 1):
            return room
        raise ValueError("No unique real device matches that target; specify its room or name.")

    def service(self, domain, service, ids, extra=None, response=False):
        result = ha("services/" + domain + "/" + service + ("?return_response" if response else ""), {"entity_id": ids, **(extra or {})})
        return result

    def execute(self, args):
        self.refresh()
        action, operation = args.get("action"), args.get("operation", "status")
        target = args.get("target", "")
        strict_entity_id = args.get("strict_entity_id", False)
        if "strict_entity_id" in args and strict_entity_id is not True:
            raise ValueError("Strict selection flag must be true")
        if strict_entity_id and action not in ("lights", "blinds"):
            raise ValueError("Strict selection supports only lights and blinds")
        if action == "ha":return self.full_access(args)
        if action == "catalog":
            return {"status": "success", **self.catalog()}
        if action in ("calendar", "weather"):
            entries = self.resolve(action, target)
            ids = [s["entity_id"] for s in entries]
            if action == "calendar":
                now = datetime.now(timezone.utc)
                result = self.service("calendar", "get_events", ids, {"start_date_time": now.isoformat(), "end_date_time": (now + timedelta(days=7)).isoformat()}, True)
            else:
                result = self.service("weather", "get_forecasts", ids, {"type": "hourly"}, True)
            data = result.get("service_response", result)
            return {"status": "success", "source": "Home Assistant", "retrieved_at": datetime.now(timezone.utc).isoformat(), "data": data}
        if action == "scene":
            if operation not in ("activate", "turn_on"):
                raise ValueError("Unsupported scene operation")
            entries = self.resolve("scene", target)
            self.service("scene", "turn_on", [s["entity_id"] for s in entries])
            return {"status": "submitted", "message": "Scene activation accepted; individual resulting device states must be inspected."}
        if action == "lights":
            entries = self.resolve("light", target, True,args.get('target_kind','auto'),strict_entity_id=strict_entity_id)
            ids = [s["entity_id"] for s in entries]
            if not ids:
                raise ValueError("No actual lights were found")
            if operation in ("status", "read"):
                return {"status": "success", "lights": [e for e in self.catalog()["entities"] if e["entity_id"] in ids]}
            if operation not in ("on", "off", "turn_on", "turn_off", "brightness"):
                raise ValueError("Unsupported light operation")
            on = operation not in ("off", "turn_off")
            extra = {}
            if operation == "brightness":
                value = args.get("value")
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
                    raise ValueError("Brightness must be 0 to 100 percent")
                extra["brightness_pct"] = value
            # Unavailable legacy light entities must not prevent reachable lamp outlets.
            eligible=[s for s in entries if s['state'] not in ('unavailable','unknown')]
            calls=[]
            for domain in ('light','switch'):
                selected=[s['entity_id'] for s in eligible if s['entity_id'].startswith(domain+'.')]
                if operation=='brightness' and domain=='switch':continue
                if selected:calls.append((domain,"turn_on" if on else "turn_off",selected,extra if domain=='light' else {}))
            if len(calls)>1:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures=[pool.submit(self.service,*call) for call in calls]
                    for future in futures:future.result()
            elif calls:self.service(*calls[0])
            expected='on' if on and args.get('value',1)!=0 else 'off'
            checkable={s['entity_id'] for s in eligible if operation!='brightness' or s['entity_id'].startswith('light.')}
            deadline=time.monotonic()+2
            while True:
                self.refresh(force=True)
                seen={s['entity_id']:s for s in self.states}
                if all(seen.get(i,{}).get('state')==expected and (operation!='brightness' or expected=='off' or abs(seen[i].get('attributes',{}).get('brightness',-1000)-args['value']*255/100)<=3) for i in checkable):break
                if time.monotonic()>=deadline:break
                time.sleep(.1)
            actual = [s for s in self.states if s["entity_id"] in ids]
            failed = [s["entity_id"] for s in actual if s["state"] != ("on" if on and args.get("value", 1) != 0 else "off") or operation == "brightness" and args["value"] > 0 and abs(s.get("attributes", {}).get("brightness", -1000) - args["value"] * 255 / 100) > 3]
            failed.extend(identifier for identifier in ids if identifier not in {s["entity_id"] for s in actual})
            if operation=='brightness':failed.extend(i for i in ids if i.startswith('switch.') and i not in failed)
            return {"status": "partial_failure" if failed else "success", "operation":operation,"target":target,"target_kind":args.get('target_kind','auto'),"count":len(ids),"observed": {s["entity_id"]: {"state": s["state"], "brightness": s.get("attributes", {}).get("brightness")} for s in actual}, "unconfirmed": failed}
        if action=='blinds':
            candidates=[s for s in self.states if s['entity_id'] in BLINDS]
            both=not target or norm(target) in ('alla','all','bada','both','rullgardinerna','rullgardiner','gardinerna')
            entries=self.exact_entity(candidates,target) if strict_entity_id else candidates if both else [s for s in candidates if target==s['entity_id'] or norm(target) in (norm(BLINDS[s['entity_id']]),norm(s.get('attributes',{}).get('friendly_name','')))]
            if strict_entity_id:both=False
            if not entries or both and len(entries)!=2:raise ValueError('Both configured roller blinds must be available; no unrelated switch will be used')
            if operation in ('read','status'):return {'status':'success','blinds':[{'name':BLINDS[s['entity_id']],'state':s['state']} for s in entries]}
            services={'down':'turn_on','close':'turn_on','off':'turn_off','turn_off':'turn_off','up':'turn_off','open':'turn_off','on':'turn_on','turn_on':'turn_on'}
            if operation not in services:raise ValueError('Unsupported roller blind operation')
            if any(s['state'] in ('unknown','unavailable') for s in entries):raise ValueError('A requested roller blind is unavailable')
            ids=[s['entity_id'] for s in entries]
            self.service('switch',services[operation],ids)
            time.sleep(.5);self.refresh(force=True)
            expected='off' if services[operation]=='turn_off' else 'on'
            actual={s['entity_id']:s['state'] for s in self.states if s['entity_id'] in ids}
            failed=[i for i in ids if actual.get(i)!=expected]
            return {'status':'partial_failure' if failed else 'success','operation':operation,'count':len(ids),'observed':actual,'unconfirmed':failed,'verification':'Home Assistant switch states; no physical position feedback'}
        if action == "music":
            entries = self.resolve("media_player", target)
            if len(entries) != 1:
                raise ValueError("Specify one Sonos coordinator or room")
            player = entries[0]
            identifier = player["entity_id"]
            attrs = player.get("attributes", {})
            coordinator = (attrs.get("group_members") or [identifier])[0]
            if operation in ("status", "read", "now_playing", "favorites"):
                catalog = self.catalog()
                return {"status": "success", "player": next(e for e in catalog["entities"] if e["entity_id"] == identifier), "favorites": self.favorites}
            services = {"play": "media_play", "resume": "media_play", "pause": "media_pause", "stop": "media_pause", "next": "media_next_track", "previous": "media_previous_track"}
            ids, extra = [coordinator], {}
            if operation in services:
                service = services[operation]
            elif operation in ("volume", "group_volume"):
                value = args.get("value")
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
                    raise ValueError("Music volume must be 0 to 100 percent")
                service, extra = "volume_set", {"volume_level": value / 100}
                ids = attrs.get("group_members", [identifier]) if operation == "group_volume" else [identifier]
            elif operation == "join":
                members = args.get("members", [])
                if not members or len(members) > 12:
                    raise ValueError("Specify Sonos rooms to join")
                resolved = [self.resolve("media_player", name)[0]["entity_id"] for name in members]
                service, extra = "join", {"group_members": list(dict.fromkeys(resolved))}
            elif operation in ("leave", "unjoin"):
                service, ids = "unjoin", [identifier]
            elif operation == "source":
                # Favorite/source names must come from the actual player capability list.
                requested = args.get("members", [""])[0] if args.get("members") else ""
                sources = [v for v in attrs.get("source_list", []) if norm(v) == norm(requested)]
                if len(sources) != 1:
                    return {"status": "needs_input", "question": "Which of your available Sonos sources should I play?", "available": attrs.get("source_list", [])}
                service, extra = "select_source", {"source": sources[0]}
            elif operation in ("favorite", "play_favorite"):
                requested = args.get("members", [""])[0] if args.get("members") else ""
                self.catalog()
                matches = [f for f in self.favorites if requested == f.get("id") or norm(requested) == norm(f.get("name"))]
                if len(matches) != 1:
                    return {"status": "needs_input", "question": "Which saved Sonos favorite should I play?", "available": self.favorites}
                service, extra = "play_media", {"media_content_type": "favorite_item_id", "media_content_id": matches[0]["id"]}
            else:
                raise ValueError("Unsupported Sonos operation")
            try:
                self.service("media_player", service, ids, extra)
            except urllib.error.HTTPError as error:
                if error.code < 500:
                    raise
                return {"status":"uncertain","error":"Sonos did not confirm the service outcome; check its state before retrying."}
            except (OSError, ValueError):
                return {"status":"uncertain","error":"Sonos did not confirm the service outcome; check its state before retrying."}
            time.sleep(.6)
            try:
                self.refresh(force=True)
            except (OSError, ValueError):
                return {"status":"submitted","accepted":True,"operation":operation,"observed":[],"verified":False,
                        "message":"Sonos accepted the command; the current player state could not be read."}
            observed = [e for e in self.catalog(refresh_favorites=False)["entities"] if e["entity_id"] in set(ids + extra.get("group_members", []))]
            expected = "playing" if operation in ("play", "resume", "favorite", "play_favorite") else "paused" if operation in ("pause", "stop") else None
            confirmed = bool(ids) and set(ids) <= {e["entity_id"] for e in observed if e["state"] == expected} if expected else False
            if operation in ("volume", "group_volume"):
                confirmed = bool(ids) and set(ids) <= {e["entity_id"] for e in observed if abs(e.get("volume_level", -1) - args["value"] / 100) < .015}
            if operation == "join":
                confirmed = all(m in next((e.get("group_members", []) for e in observed if e["entity_id"] == coordinator), []) for m in extra["group_members"])
            if operation in ("leave", "unjoin"):
                confirmed = any(e["entity_id"] == identifier and e.get("group_members", [identifier]) == [identifier] for e in observed)
            if operation == "source":
                confirmed = any(e.get("source") == extra["source"] for e in observed)
            if operation in ("next", "previous", "favorite", "play_favorite"):
                changed = any(e.get("media_title") and e.get("media_title") != attrs.get("media_title") for e in observed)
                confirmed = bool(observed) and (changed or operation in ("favorite", "play_favorite") and player["state"] != "playing" and confirmed)
            return {"status": "success" if confirmed else "submitted", "operation": operation, "observed": observed, "accepted":True, "verified": confirmed, "voice_volume_unchanged": True}
        raise ValueError("Unsupported home action")


def main():
    import fcntl
    lock = open("/tmp/mirror-home-agent.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    home = Home()
    try:
        ledger = json.loads(LEDGER.read_text())
    except (OSError, ValueError):
        ledger = {}
    jobs = queue.Queue(maxsize=1)
    receipts = queue.SimpleQueue()
    busy = threading.Event()
    snapshot = None

    def log_failure(stage, error):
        # No HTTP response bodies, credentials, entity states or command args.
        code = str(error.code) if isinstance(error, urllib.error.HTTPError) else ""
        print("Mirror HA bridge:", stage, type(error).__name__, code, file=sys.stderr, flush=True)

    def refresh_snapshot():
        nonlocal snapshot
        reported_at = 0
        while True:
            try:
                home.refresh()
                data = {**home.catalog(), "state_fresh": bool(home.states_at)}
                try:
                    data["host_metrics"] = home.host_metrics()
                    data["capabilities"].append("host_metrics_v1")
                except (OSError, ValueError):
                    pass
                snapshot = data
            except Exception as error:
                if time.monotonic() - reported_at >= 30:
                    log_failure("state refresh", error)
                    reported_at = time.monotonic()
            time.sleep(2)

    def persist():
        temporary = LEDGER.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(ledger, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, LEDGER)

    def execute_jobs():
        while True:
            job, deadline = jobs.get()
            identifier = job["id"]
            try:
                if identifier in ledger:
                    result = ledger[identifier]
                elif time.monotonic() >= deadline:
                    result = {"status":"blocked","not_sent":True,"error":"Command expired before execution."}
                else:
                    ledger[identifier] = {"status":"uncertain","error":"Action started; inspect state before retrying."}
                    persist()
                    try:
                        result = home.execute(job["arguments"])
                    except Exception as error:
                        result = {"status":"failed","error":str(error)[:200]}
                    ledger[identifier] = result
                    for old in list(ledger)[:-100]:
                        ledger.pop(old, None)
                    persist()
            except Exception as error:
                log_failure("job journal", error)
                result = {"status":"uncertain","error":"Job receipt could not be saved; inspect state before retrying."}
            finally:
                receipts.put({"id": identifier, "result": result})
                busy.clear()

    threading.Thread(target=refresh_snapshot, daemon=True, name="mirror-ha-discovery").start()
    threading.Thread(target=execute_jobs, daemon=True, name="mirror-ha-actions").start()
    pending, delay, next_snapshot, last_error = [], .4, 0, 0
    while True:
        try:
            while not receipts.empty():
                pending.append(receipts.get())
            # Do not collect another job until the only action slot is free.
            body = {"results": pending, "slots": int(not busy.is_set() and bool(home.states_at))}
            now = time.monotonic()
            if snapshot and now >= next_snapshot:
                body["snapshot"] = {**snapshot, "state_fresh": time.time() - home.states_at < 120}
            response = request(PI, body, timeout=5)
            pending = []
            if "snapshot" in body:
                next_snapshot = now + 4
            if response.get("need_snapshot"):
                next_snapshot = 0
            for job in response.get("jobs", [])[:1]:
                if busy.is_set():
                    pending.append({"id": job["id"], "result":{"status":"blocked","not_sent":True,"error":"Bridge action slot is busy."}})
                else:
                    busy.set()
                    ttl = max(0, min(22, job.get("ttl_ms", 10000) / 1000))
                    jobs.put_nowait((job, now + ttl))
            delay = .15 if busy.is_set() else .4
        except Exception as error:
            next_snapshot = 0
            delay = min(5, max(.5, delay * 2))
            if time.monotonic() - last_error >= 30:
                log_failure("Pi check-in", error)
                last_error = time.monotonic()
        time.sleep(delay)


if __name__ == "__main__":
    main()
