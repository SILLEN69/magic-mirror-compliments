<p align="center"><img src="docs/assets/jarvis-wave.svg" width="560" alt="Spegelns cyanrosa ljudvåg i talande läge"></p>

# Jarvis · en spegel som lyssnar på knackningar

Dubbelknacka på ramen och fråga **”Vad är klockan?”**. Orden dyker upp på glaset och Jarvis svarar genom högtalaren. Säg **”Släck alla lampor i huset”** och följ upp med **”Sätt på dem igen”**. Med en ansluten Home Assistant-installation läser spegeln tillbaka lampornas tillstånd och berättar om någon saknas.

[Snabbstart](#snabbstart) · [Bygg din egen](#bygg-din-egen) · [Kopplingsschema](#kopplingsschema) · [Prova och felsök](#prova-och-felsök) · [Hitta i koden](#hitta-i-koden)

## Snabbstart

Har du redan MagicMirror² i `~/MagicMirror` på din Raspberry Pi? Koppla först in [LIS3DH och I²S-ljudet](#kopplingsschema) och aktivera I²C. Du behöver samma ljudkort och PulseAudio-enhetsnamn som i [referensbygget](#bygg-din-egen), Python 3.9–3.11, Git och en OpenAI-nyckel med åtkomst till projektets modeller.

Öppna en terminal på Pi:n som samma användare som kör spegeln. Kör hela raden en gång.

~~~bash
git clone https://github.com/SILLEN69/magic-mirror-compliments ~/jarvis && bash ~/jarvis/install.sh
~~~

Ange din API-nyckel när skriptet frågar. **Starta sedan om MagicMirror som vanligt.** Om din process heter `mm` i PM2 kör du `pm2 restart mm`. Låt ramen stå still i tio sekunder. Säg ”Hey Jarvis, vad är klockan?” Avsluta med ”Hej då Jarvis” och prova två snabba knackningar.

[Installationsskriptet](install.sh) kontrollerar sensorn och ljudkortet, installerar saknade paket och läser in väckordet. Det sparar en kopia av `config.js` i `~/.config/mirror-assistant/` och lägger till två moduler. Röstprogrammet och bakgrundsprocessen startar med spegeln. Hoppa över de manuella installationsstegen nedan. Vill du styra lamporna följer du [guiden för Home Assistant](#4-anslut-home-assistant).

Skriptet är för första installationen. Om du redan har Jarvis, använder en konfigurationsmall eller har andra ljudenheter, läs den manuella guiden först. Om hämtningen lyckades men installationen avbröts kan du rätta felet och köra `bash ~/jarvis/install.sh` igen.

## Så fungerar spegeln

~~~mermaid
flowchart LR
  K[Två knackningar] --> S[LIS3DH via I²C]
  V[Hey Jarvis] --> W[Lokalt väckord]
  S --> P[Raspberry Pi 4]
  W --> P
  P <-->|Tal och svar| L[GPT-Live]
  P --> M[MagicMirror² och ljudvågen]
  P --> A[Högtalare]
  P <-->|Ljuskommandon och tillstånd| H[Home Assistant]
  P <-->|Friare frågor| B[GPT-6.1 Sol]
~~~

## Kopplingsschema

![Raspberry Pi-stift för LIS3DH och I²S-ljud](docs/assets/kopplingsschema.jpg)

LIS3DH mäter ramens acceleration i tre riktningar. Två korta impulser med **55–350 ms mellanrum** väcker spegeln. Filtret jämför hur mycket rörelse som ligger kring själva stöten med hur länge ramen fortsätter vibrera. Det hjälper till att skilja en lätt knackning från dörren som stängs intill spegeln.

![Uppmätt dubbelknackning med 191 ms mellan impulserna](docs/assets/knackmatning.png)

## Bygg din egen

Referensbygget använder Raspberry Pi 4 Model B, Raspberry Pi OS med skrivbord och PulseAudio, Python 3.9, MagicMirror² 2.29, en skärm bakom halvgenomskinlig spegel, LIS3DH, I²S-mikrofon, förstärkare och högtalare. Vissa sökvägar i verktygen utgår från användaren **pi** och hemkatalogen **/home/pi**. Utgå från en ny installation eller säkerhetskopiera befintliga moduler innan du kopierar filer.

### 1. Koppla in och kontrollera hårdvaran

Bryt strömmen. Anslut LIS3DH till I²C-buss 1 med 3,3 V-logik och gemensam jord enligt bilden. Fäst sensorn stadigt mot ramen. Följ ljudkortets datablad för matning, kanalval och högtalarutgång. Starta Pi:n och aktivera I²C under *Interface Options* i **sudo raspi-config**.

~~~bash
git clone https://github.com/SILLEN69/magic-mirror-compliments.git ~/jarvis-src
cd ~/jarvis-src
sudo apt update
sudo apt install python3-venv python3-smbus python3-requests python3-websocket python3-scipy pulseaudio pulseaudio-utils alsa-utils sox i2c-tools libopenblas0-pthread
~~~

För motsvarande ljudhårdvara, kopiera **hardware/mirror-audio.dtbo** till den aktiva overlays-mappen under /boot eller /boot/firmware. Lägg till **dtoverlay=mirror-audio** och **dtparam=i2c_arm=on** i motsvarande config.txt och starta om. Kontrollera in- och utgångarna med **arecord -l**, **aplay -l** och **pactl list short sources**. [PulseAudio-exemplet](hardware/default.pa.example) visar hur mikrofonen får namnet mirror_microphone. Kontrollera de fysiska enhetsnamnen före användning i ~/.config/pulse/default.pa och ladda sedan om användarens PulseAudio. Anpassa MASTER och RAW_MASTER i assistant.py om du använder ett annat ljudkort.

### 2. Installera spegeln och röstprogrammet

Installera [MagicMirror²](https://docs.magicmirror.builders/getting-started/installation.html) i ~/MagicMirror och kontrollera att klockan visas i skrivbordssessionen. Installera PM2 om det saknas med **npm install -g pm2**. Kopiera sedan projektfilerna.

~~~bash
cd ~/jarvis-src
cp -r mirror-assistant ~/
cp -r modules/MMM-MirrorConversation modules/MMM-SiriWaveLine ~/MagicMirror/modules/
cd ~/mirror-assistant
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install 'numpy<2' 'openwakeword==0.6.0' tflite-runtime
.venv/bin/python -c "from openwakeword.utils import download_models; download_models(['hey_jarvis'])"
.venv/bin/python setup_key.py
~~~

Välj en Python- och processorversion med kompatibla binärpaket. Referensens 32-bitarsmiljö använde anpassade TFLite-beroenden. På andra Pi-installationer behöver paketen passa den valda arkitekturen. Modellerna hämtas från [openWakeWord](https://github.com/dscripka/openWakeWord). API-kontot behöver tillgång till modellerna i assistant.py och api_worker.py. Prova modell och hårdvara innan du startar tjänsten.

~~~bash
.venv/bin/python -c "from openwakeword.model import Model; Model(wakeword_models=['hey_jarvis'], inference_framework='tflite')"
.venv/bin/python assistant.py --check
~~~

Kontrollen ska hitta LIS3DH på 0x18 eller 0x19 och kunna öppna ljudet. Kör den medan rösttjänsten är stoppad. Lägg till posterna från [modulexemplet](examples/modules.js) i listan modules i ~/MagicMirror/config/config.js.

<details>
<summary>Referensbyggets alternativ för 32-bitars ARM och Python 3.9</summary>

På armv7 kan standardinstallationen stanna när pip försöker installera ONNX. För den här spegeln används enbart TFLite för väckordet. Kör följande i en ny virtuell miljö med systempaket, från ~/mirror-assistant. Paketverktyget patch behövs. Modellerna hämtas separat även här.

~~~bash
.venv/bin/python -m pip install 'numpy==1.26.4' 'tflite-runtime==2.13.0' tqdm requests
.venv/bin/python -m pip install --no-deps 'openwakeword==0.6.0'
OWW_DIR=$(.venv/bin/python -c "import importlib.util; print(next(iter(importlib.util.find_spec('openwakeword').submodule_search_locations)))")
.venv/bin/python -c "from pathlib import Path; import sys; p=Path(sys.argv[1]); p.write_text(p.read_text())" "$OWW_DIR/__init__.py"
patch --forward -d "$OWW_DIR" -p1 < ~/jarvis-src/hardware/openwakeword-arm32.patch
.venv/bin/python -c "from openwakeword.utils import download_models; download_models(['hey_jarvis'])"
~~~

Använd ett hjul som matchar cp39 och armv7l om pip saknar ett kompatibelt TFLite-paket i ditt index. Kontrollera sedan modellen och kör hårdvaruprovet ovan. Patchen gäller openWakeWord 0.6.0 och gör två importer för valfri träning och ONNX-baserad röstdetektering villkorliga.

</details>

### 3. Starta och prova rösten

Öppna en terminal i Pi:ns grafiska session. På referensskärmen används DISPLAY=:0. Om MagicMirror redan hanteras av PM2, starta om den befintliga processen i stället för att skapa en till.

~~~bash
pm2 start ~/mirror-assistant/api_worker.py --name mirror-api --interpreter /home/pi/mirror-assistant/.venv/bin/python
pm2 start ~/jarvis-src/examples/start-mirror.sh --name mm --interpreter bash
pm2 status
~~~

Modulen startar själv röstprocessen. Låt ramen stå still under kalibreringen. Säg ”Hey Jarvis” och ställ en fråga. Avsluta med ”Hej då Jarvis”. Om båda processerna fungerar, använd **pm2 save** och följ [PM2:s autostartguide](https://pm2.keymetrics.io/docs/usage/startup/) för din användare och skrivbordsmiljö.

### 4. Anslut Home Assistant

1. Kontrollera att lampan går att styra direkt i Home Assistant. Ange Pi:ns LAN-adress i miljövariabeln **MIRROR_PI_IP** och Home Assistant-värdens adress i **MIRROR_HA_IP** för processen mm. Efter ändring kan PM2 läsa in miljön med **pm2 restart mm --update-env**. Låt MagicMirror lyssna på rätt nätverksgränssnitt och lägg till HA-värden i MagicMirrors IP-tillåtelselista. Behåll åtkomsten begränsad till ditt lokala nät.
2. Kopiera [home_agent.py](modules/MMM-MirrorConversation/home_agent.py) till Home Assistants SSH-tillägg med Python och åtkomst till Supervisor-API:t. I tillägget sätter du **MIRROR_BASE_URL** till Pi:ns lokala basadress inklusive port 8080. Starta med **python3 home_agent.py** i tilläggets egen miljö. Token läses där från SUPERVISOR_TOKEN. Ordna autostart i samma miljö efter provet.
3. Anpassa **LIGHT_SWITCHES** och **BLINDS** i agenten till egna enhets-ID:n. I assistant_runtime.py, funktionen set_house_lights, finns extra lamputtag och namnpar för samma enhet. Byt ut exemplen mot egna verifierade lampor eller använd tomma samlingar. Kontrollera särskilt uttag som även kan styra andra apparater.
4. Öppna spegelns lokala adminsida på Pi:n under **/MMM-MirrorConversation/admin/** och kontrollera bryggans status. Börja med en lampa som syns från spegeln och kontrollera både dess verkliga tillstånd och assistentens svar.

## Prova och felsök

| Prova | Förväntat resultat | Om något går fel |
|---|---|---|
| ”Hey Jarvis, vad är klockan?” | Texten visas och ett begripligt svar hörs. | Kontrollera TFLite-modellen, den råa mikrofonen och PM2-loggen för mm. |
| Två lätta knackningar | Samtalsvyn öppnas. En ensam knackning ignoreras. | Kontrollera I²C-buss 1, gemensam jord och sensorns fäste. |
| Öppna dörren bredvid spegeln | Spegeln ligger kvar i vila. | Prova kalibrering på den monterade ramen. |
| ”Släck alla lampor”, sedan ”Sätt på dem igen” | Samma ljusgrupp styrs och otillgängliga enheter redovisas. | Jämför transkriptionen med vad du sa och kontrollera bryggan i Home Assistant. |
| ”Hej då Jarvis” | Samtalet stängs och nästa väckning fungerar. | Om du ser text men saknar ljud, kontrollera utgången mirror_voice_speaker med pactl. |

Kör regressionstesterna utan att aktivera lampor eller göra betalda anrop.

~~~bash
cd ~/mirror-assistant
.venv/bin/python -m unittest -q test_assistant test_mirror_bridge test_activation_budget test_api_worker test_conversation_repairs test_runtime test_home_installer
~~~

## Hitta i koden

| Sökväg | Innehåll |
|---|---|
| [mirror-assistant](mirror-assistant/) | Sensorfilter, ljud, röstsessioner, svenska kommandon, modellarbete, lokala verktyg och tester. |
| [MMM-MirrorConversation](modules/MMM-MirrorConversation/) | Start av rösttjänsten, lokal administration och brygga till Home Assistant. |
| [MMM-SiriWaveLine](modules/MMM-SiriWaveLine/) | Vågformen, undertexter och visualisering av resultat. |
| [hardware](hardware/) | Ljudöverlagring, PulseAudio-exempel och fristående test av sensor och volym. |
| [Övriga moduler](modules/) | Valfria vyer för utomhustemperatur och halltrafik. Trafikkartan är en schematisk exempelrutt. |

I vila behandlas väckordet lokalt. Under ett samtal skickas tal till rösttjänsten. API-nyckeln anges lokalt och får filrättigheten 0600. Inställningar, databaser och inspelningar hör hemma på den egna Pi:n.

**Erkännande.** Vågformen bygger på [VoiceOrbs av Alexis Munoz](https://github.com/amunozdev/voiceorbs). README-loggan är ritad med projektets vågrenderare i talande läge. Modulens [MIT-licens](modules/MMM-SiriWaveLine/LICENSE) följer med.
