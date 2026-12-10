"""High-confidence voice shortcuts. Complex/general requests stay with Sol API."""
import re
from assistant_runtime import normalize


def room_name(text,rooms):
    value=re.sub(r'^(?:inne\s+)?(?:i|pa|for)\s+','',normalize(text)).strip()
    for room in rooms:
        base=normalize(room)
        variants={base,base+'s',base+'et',base+'ets',base+'en',base+'ens'}
        if base.endswith('rum'):variants.update((base+'met',base+'mets'))
        if value in variants:return room
    return None


HOUSE = r"(?:i (?:hela )?huset|i hela hemmet|hemma|in (?:the |the whole |my )?house|throughout the house)"
WHOLE_HOUSE = re.compile(
    rf"(?:(?:alla (?:lampor(?:na)?|ljus(?:en)?)|all belysning|all (?:the )?lights)(?: {HOUSE})?"
    rf"|(?:lamporna|belysningen|ljuset|the lights) {HOUSE}|(?:hela huset|the whole house))"
)
LIGHT_ACTION = re.compile(r"(slacka?|stang(?:a)? av|sla av|turn off|switch off|tanda?|satt(?:a)? pa|sla pa|turn on|switch on) (.+)")
FOLLOWUP = re.compile(r"(?:dem|dom|lamporna|belysningen|them|the lights)(?: (?:igen|istallet|again|instead))?")
UNCLEAR_HOUSE = re.compile(r"(?:all[ae]n?|alla)(?: pa det| i| i det)? huset")


def lighting_words(value):
    value = " ".join(re.sub(r"[,!]+", " ", normalize(value)).split()).strip(" .?")
    value = re.sub(r"^(?:(?:hej jarvis|hey jarvis|jarvis|okej|okay|ok|ja|snalla|please|nu|du) )+", "", value)
    value = re.sub(r"^(?:kan du(?: vara snall och)?|skulle du kunna|jag vill att du|vi kan|can you|could you|let.s) ", "", value)
    value = re.sub(r"(?: (?:nu|tack|ar du snall|please|now|via home assistant|med home assistant|using home assistant))+$", "", value)
    return value


def house_lighting(text, previous_user, previous_scope, confirmation):
    words = lighting_words(text)
    words = re.sub(r"^(?:nej|no) (?=.+ (?:istallet|instead)$)", "", words)
    if "?" in text and not (re.search(r"\b(?:kan du|skulle du kunna|can you|could you)\b", normalize(text))
                             and text.count("?") == 1 and text.rstrip().endswith("?")):
        return None
    if confirmation and normalize(text).strip(" .!") in ("ja", "japp", "precis", "ja precis", "yes", "alla lampor", "ja alla lampor"):
        return "set_lights", {"state": confirmation, "room": "all"}
    words = re.sub(r"^(turn|switch) (.+) (on|off)( again)?$", r"\1 \3 \2\4", words)
    match = LIGHT_ACTION.fullmatch(words)
    if not match:
        return None
    verb, target = match.groups()
    state = "off" if verb.startswith(("slack", "stang", "sla av")) or verb.endswith("off") else "on"
    if UNCLEAR_HOUSE.fullmatch(target):
        return "clarify_lights", {"state": state}
    if FOLLOWUP.fullmatch(target):
        previous = re.fullmatch(r"(?:tand|satt pa|bring up|turn on|switch on|slack|stang av|turn off) (.+)", lighting_words(previous_user))
        if previous_scope or previous and WHOLE_HOUSE.fullmatch(previous[1]) and previous[1] not in ("hela huset", "the whole house") and "?" not in previous_user:
            return "set_lights", {"state": state, "room": previous_scope or "all"}
        return None
    target = re.sub(r" (?:igen|again)$", "", target)
    if WHOLE_HOUSE.fullmatch(target):
        if target in ("hela huset", "the whole house") and not verb.startswith(("slack", "tand")):
            return None
        return "set_lights", {"state": state, "room": "all"}
    return None


def intent(text,last_room='',previous_user='',previous_scope='',confirmation=None):
    value=normalize(text).strip(' .!?')
    if any(c in text for c in ('"','“','”','«','»')):return None
    lighting = house_lighting(text, previous_user, previous_scope, confirmation)
    if lighting:
        return lighting
    value=re.sub(r'^(?:(?:eh+m?|o+h|hmm?|mm|okej|ja|alltsa|tja|du)[, .!?-]+\s*)+','',value)
    if 'vanta' in value:value=value.rsplit('vanta',1)[1].strip(' ,.!?')
    value=re.sub(r'^(?:men |ja |okej )?(?:kan du vara snall och|kan du|skulle du kunna|jag vill att du|jag vill|snalla|please|can you|could you)\s+','',value)
    value=re.sub(r'\s+(?:tack|ar du snall|please)$','',value)
    if value in ('hur gar det','hur gick det','ar du klar','ar codex klar','vad gor codex','vad haller codex pa med','hur gar det med jobbet','hur gar det med codex jobbet','vad hander','vad hander nu','vad gor du','what is happening',"what's happening",'how is it going','are you done'):
        return 'tasks',{'action':'status'}
    if re.match(r'^(?:ar|lyser|vilka|kolla om|kontrollera om|se om)\b',value) and re.search(r'\b(?:lamp\w*|belysning\w*|ljus\w*)\b',value):
        m=re.search(r'.*\b(?:i|pa) ([a-z ]+)$',value)
        return 'home_status',{'room':m[1] if m else last_room}
    if re.search(r'\b(?:inte|not|om|if)\b',value):return None
    candidate = LIGHT_ACTION.fullmatch(lighting_words(text))
    if candidate and WHOLE_HOUSE.fullmatch(candidate[2]):
        return None
    m=re.fullmatch(r'(slacka?|stang(?:a)? av|sla av|tanda?|satt(?:a)? pa|sla pa)\s+(.+)',value)
    if m and '?' not in m[2] and not re.search(r'\b(?:och|men|sedan|sen|forutom|utom|bortsett)\b',m[2]):
        noun=r'\b(?:lamp(?:a|an|or|orna)|belysning(?:en)?|ljus(?:et|en)?)\b'
        if re.search(noun,m[2]) or m[1].startswith(('slack','tand')) and re.match(r'^(?:inne\s+)?i\s+\S',m[2]):
            room=re.sub(noun,'',m[2])
            room=re.sub(r'\b(?:alla|bada|de|dom|mina)\b','',room)
            room=' '.join(re.sub(r'[,.;!?]',' ',room).split())
            room=re.sub(r'^(?:inne\s+)?(?:i|pa|for)\s+','',room).strip()
            if room in ("all", "hela huset", "huset"):
                return None
            return 'set_lights',{'state':'off' if m[1].startswith(('slack','stang','sla av')) else 'on','room':room or last_room}
    m=re.fullmatch(r'(dra(?:g)? ner|sank|stang(?:a)? av|dra(?:g)? upp|hoj|satt(?:a)? pa) (?:(?:bada|alla|mina|de|dom) )?(rullgardinerna|rullgardiner|gardinerna|rullgardin [12])',value)
    if m:return 'home_control',{'action':'blinds','operation':{'dra ner':'down','drag ner':'down','sank':'down','dra upp':'up','drag upp':'up','hoj':'up','stang av':'off','stanga av':'off','satt pa':'on','satta pa':'on'}[m[1]],'target':m[2] if m[2].startswith('rullgardin ') else 'bada'}
    if value in ('vad ar det for vader','vad ar det for vader ute','vad ar det for vader utomhus','hur ar vadret','hur ar vadret ute','hur varmt ar det ute','vad ar temperaturen utomhus'):
        return 'weather',{}
    if re.fullmatch(r'(?:hur (?:ser|blir|ar)|vad (?:blir|ar)) (?:det for )?(?:vadret|vader)(?: ut)?(?: ute| utomhus| har| idag| just nu)?',value):
        return 'weather',{}
    if value in ('vad ar klockan','hur mycket ar klockan'):
        return 'everyday',{'action':'time'}
    m=re.fullmatch(r'(?:vad ar|hur mycket ar) klockan i (san francisco|new york|london|stockholm|tokyo)',value)
    if m:return 'everyday',{'action':'time','timezone':{'san francisco':'America/Los_Angeles','new york':'America/New_York','london':'Europe/London','stockholm':'Europe/Stockholm','tokyo':'Asia/Tokyo'}[m[1]]}
    m=re.fullmatch(r'(?:vad ar det for vader|hur ar vadret|hur varmt ar det|hur ser vadret ut|vad blir det for vader) i ([a-z ]{2,60})',value)
    if m and not re.search(r'\b(?:imorgon|idag|och|nasta)\b',m[1]):return 'weather',{'location':m[1]}
    m=re.fullmatch(r'(?:visualisera|visa) ([0-9+*/(). -]{3,80})',value)
    if m:return 'everyday',{'action':'calculate','text':m[1]}
    m=re.fullmatch(r'(?:vad ar|vad blir|hur mycket ar) (.+)',value)
    if m:
        expression=m[1]
        numbers={'ett':'1','en':'1','tva':'2','tre':'3','fyra':'4','fem':'5','sex':'6','sju':'7','atta':'8','nio':'9','tio':'10'}
        for word,number in numbers.items():expression=re.sub(r'\b'+word+r'\b',number,expression)
        for word,operator in (('delat med','/'),('plus','+'),('minus','-'),('ganger','*')):expression=expression.replace(word,operator)
        if re.fullmatch(r'[0-9+*/(). -]{3,80}',expression):return 'everyday',{'action':'calculate','text':expression}
    # Mixed controls need the full registry, e.g. lights AND motor heaters.
    # A lighting-only interpreter cannot fulfill those requests faithfully.
    return None


def result_text(name,args,result):
    state=result.get('status')
    if state!='success':
        if state=='unavailable':return result.get('message') or 'Enheten går inte att nå i Home Assistant just nu.'
        if state=='partial_failure':
            confirmed=max(0,result.get('count',len(result.get('observed',{})))-len(result.get('unconfirmed',[])))
            if name=='set_lights' and confirmed:
                lamps='en lampa' if confirmed==1 else f'{confirmed} lampor'
                return f"{'Släckt' if args.get('state')=='off' else 'Tänt'} för {lamps}. {len(result.get('unconfirmed',[]))} gick inte att ändra eller bekräfta."
            return 'Jag kunde inte bekräfta att alla enheter ändrades.'
        if state in ('submitted','uncertain'):return result.get('message') or 'Kommandot skickades, men resultatet är inte bekräftat ännu.'
        return result.get('question') or 'Det gick inte att bekräfta åtgärden. Ingen lyckad ändring är bekräftad.'
    if name=='home_request':return result.get('text') or result.get('question') or 'Jag kunde inte tolka hemkommandot.'
    if name=='set_lights':
        if args.get('state')=='off':return 'Släckt.'
        return 'Tänt.'
    if name=='set_blinds':return 'Nerkommandot är skickat till båda gardinerna.' if args['direction']=='down' else 'Uppkommandot är skickat till båda gardinerna.'
    if name=='home_status':
        home=result.get('home',{})
        if not home.get('available'):return 'Home Assistant går inte att nå just nu.'
        rooms=home.get('rooms',{})
        selected=room_name(args.get('room',''),rooms) if args.get('room') else None
        if selected:rooms={selected:rooms[selected]}
        elif args.get('room'):return 'Jag hittar inte det rummet i Home Assistant.'
        return ' '.join(f"{room}: {r.get('on',0)} lampor på, {r.get('off',0)} av"+(f", {r['unavailable']} går inte att nå" if r.get('unavailable') else '')+'.' for room,r in rooms.items())
    if name=='home_control':
        n=result.get('count',len(result.get('observed',{})))
        if args['action']=='lights':return f"De {n} lamporna i {args['target']} är {'avstängda' if args['operation']=='off' else 'tända'} enligt Home Assistant."
        if args['action']=='blinds':
            verb={'off':'stängt av','on':'satt på','down':'skickat nerkommandot till','up':'skickat uppkommandot till'}[args['operation']]
            return f"Jag har {verb} {'båda rullgardinerna' if n==2 else args['target']} i Home Assistant."
    if name=='weather':return f"Det är {result['temperature_c']:g} grader ute och {result['condition'].lower()}."
    if name=='tasks':
        rows=result.get('tasks',[])
        if not rows:return 'Inget pågående eller tidigare bakgrundsjobb hittades.'
        task=rows[0]
        if task['state']=='completed':
            details=[line for line in task.get('result','').splitlines() if not line.startswith(('Local preview','Files:','/home/'))]
            return 'Jobbet är klart. '+(' '.join(details))[:350]
        return task['phase']+'.'
    if name=='everyday':
        if args['action']=='time':return 'Klockan är '+result['time'][11:16]+'.'
        if args['action']=='calculate':return f"{args['text']} blir {result['result']}. Nu visas det på skärmen."
    return result.get('text') or 'Åtgärden är bekräftad.'


def execute(runtime,name,args,identifier,text,cancelled=None,voice_scope=None):
    if cancelled and cancelled.is_set():return {'status':'cancelled','text':'Jag avbröt det tidigare kommandot.'}
    if name == "clarify_lights":
        verb = "släcka" if args["state"] == "off" else "tända"
        return {"status": "needs_input", "text": f"Menar du att jag ska {verb} alla lampor i huset?"}
    if name=='home_request':
        from home_nlu import execute as interpret_home
        return interpret_home(runtime,args['text'],identifier,cancelled)
    if name=='set_lights':
        args=dict(args)
        if args.get("room") == "all":
            result = runtime.dispatch(name, args, identifier, text, voice_scope=voice_scope)
            return {**result, "text": result_text(name, args, result)}
        context=runtime.home_context()
        if not context.get('available'):return {'status':'blocked','text':'Home Assistant går inte att nå just nu.'}
        if not args.get('room'):return {'status':'needs_input','question':'I vilket rum vill du ändra lamporna?','text':'I vilket rum vill du ändra lamporna?'}
        actual=room_name(args['room'],context.get('rooms',{}))
        if actual:args['room']=actual
        room=context.get('rooms',{}).get(args['room'],{})
        if room.get('lights') and room['lights']==room.get('unavailable'):
            return {'status':'unavailable','text':f"Lampan i {args['room']} går inte att nå i Home Assistant just nu. Jag har inte kunnat ändra den."}
    result=runtime.dispatch(name,args,identifier,text,voice_scope=voice_scope)
    return {**result,'text':result_text(name,args,result)}
