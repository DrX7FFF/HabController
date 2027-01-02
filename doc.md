# Documentation HabController

Organisation des dépôts, déclaration des équipements et appairage : voir `README.md`.

## Rechargement de la configuration

« Recharger la configuration » (page Administration, `POST /api/sync/load`) ne recharge que
les parties de HabConfig modifiées depuis le dernier chargement (contenu des fichiers comparé,
pas leur date), avec ce qui en dépend :

| Modifié              | Rechargé                                                              |
|----------------------|-----------------------------------------------------------------------|
| `devices/`           | tout : équipements arrêtés et reconnectés, puis tout le reste         |
| `automations/`       | les automatisations seules                                            |
| `datalog.toml`       | le datalog seul                                                       |
| `dashboard/`         | écrans et graphiques                                                  |

« Contrôler » indique les fichiers modifiés et ce qui sera rechargé. Le reste (`pairing/`,
README…) n'est jamais relu. `habctrl.toml` modifié : redémarrage, par la section Application.

- **Automatisations seules** : les équipements restent connectés et gardent leur état ; les
  automatisations sont désabonnées, celles en cours et les minuteurs annulés (les commandes
  déjà parties vont à leur terme), puis `automations/` est relu. Les variables d'un script
  repartent de leur valeur initiale, sauf celles annotées `KeepOnReload`, et rien ne se
  déclenche avant le prochain changement d'un équipement ; `@app_reload` est appelé.
- **Datalog seul** : le nouveau prend la relève, l'ancien finit ses envois en cours.
- **Rechargement complet** (`devices/`) : comme un redémarrage sans quitter le programme (clé
  Zigbee rouverte, connexions HomeKit refaites) ; les automatisations et commandes en cours
  sont annulées, et un capteur sur pile reste injoignable jusqu'à son prochain message.

Le code de HabController (pilotes, `core/`) n'est pas rechargé. Les pages ouvertes reçoivent
les nouveaux écrans et graphiques.

## Erreurs de configuration

Au démarrage comme au rechargement, une erreur dans la configuration n'arrête jamais le
programme : la partie en erreur est ignorée, le reste est chargé. Un fichier de `devices/` ou
d'`automations/` en erreur est ignoré en entier ; un bloc de `screens.toml` ou un graphique de
`dashboard/charts/` incorrect est ignoré seul ; un `screens.toml`, fichier de `dashboard/charts/`
ou `habctrl.toml` illisible compte pour vide ; un équipement qui ne démarre pas reste injoignable. Chaque erreur
est journalisée (`temp/system.log`, avec la pile d'appels) et listée sur la page Administration ;
la page Commandes signale leur nombre dans son bandeau.

## Automatisations

Fonctions déclenchées par les événements des équipements. Un fichier par sujet dans
`automations/`, chargé au démarrage. Les équipements s'importent depuis le fichier de
`devices/` qui les déclare :

```python
from core.automation import *             # types d'événement, Timer, log
from devices.salon import capteur, fp2, salon
from devices.cuisine import cuisine
from devices.devices import bouton

@capteur.event_presence
async def eclairage(event: EventBool):   # event.device, event.time, event.old, event.new
    if event.new and capteur.connected:
        salon.switch(True)                  # action : commande envoyée en tâche de fond
        cuisine.switch(True)

@fp2.event_zone
async def zone(event: EventZone):          # + event.zonename : nom de zonemapping (ou numéro)
    if event.zonename == "Global" and event.new:
        ...

@bouton.event_action
async def appui(event: EventAction):             # event.action : nom du correctif zha-quirks
    if event.action == "on_press":          # event.value : valeur éventuelle (angle du cube…)
        salon.toggle()
```

- **Événements** : chaque pilote déclare les siens. Après `@salon.event_`, l'éditeur propose ceux
  de l'équipement, et le type de `event` est vérifié s'il est annoté. Un attribut donne
  `EventBool`, `EventInt`, `EventFloat` ou `EventStr` selon son type, `event_zone` donne
  `EventZone`, `event_action` donne `EventAction` ; tous les équipements ont `event_connected`.
- **Déclenchement** : un appel par attribut changé, à la première valeur reçue (`event.old`
  vaut `None`) puis à chaque valeur différente de la précédente. Un équipement injoignable ne
  déclenche que `event_connected` ; ses attributs gardent leur dernière valeur, rien ne se
  déclenche s'ils reviennent identiques. Un changement envoyé par HabController lui-même
  déclenche aussi l'événement.
- Les événements d'un même équipement sont traités un par un, dans l'ordre d'arrivée : une
  fonction qui attend longtemps retarde les suivants (utiliser un `Timer`). Une erreur dans une
  automatisation n'arrête pas les autres.
- Une même fonction peut être décorée sur plusieurs équipements (`event.device`).
- Un `event_` d'attribut qui ne se déclenchera jamais (attribut non suivi dans `reports`, absent
  de l'appareil) est signalé dans le journal une fois les appareils rattachés ; l'automatisation
  est gardée.
- **Lecture** : un attribut vaut `None` si l'équipement est injoignable (l'attribut disparaît
  de son état).
- **Actions** : les attributs se lisent, les méthodes agissent (`salon.switch(True)`). Une
  action ne bloque pas et ne lève rien si l'équipement est injoignable (c'est journalisé) ; les
  actions d'un même équipement partent dans l'ordre. Écrire un attribut
  (`salon.on = True`) est refusé par Python.
- **Minuteur** : `Timer(délai_s, action)` appelle `action()` (fonction simple ou async) à la
  fin du délai. `start()` (re)lance le décompte depuis zéro, même s'il tourne déjà : un seul
  minuteur, quel que soit le nombre de départs ; `cancel()` l'arrête ; `running` indique s'il
  tourne. Annulé au rechargement.

```python
def eteindre():
    salon.switch(False)

extinction = Timer(5 * 60, eteindre)

@capteur.event_presence
async def eclairage(event: EventBool):
    if event.new:
        extinction.cancel()
        salon.switch(True)
    else:
        extinction.start()                # extinction 5 min après le dernier départ
```
- **Téléphone** (appli ntfy, topic affiché sur la page Administration) : `notify(texte)` envoie
  une notification ; `Question(texte, {"Libellé": action ou None})` déclare une fois, comme un
  `Timer`, une notification à boutons (trois au plus) : `.ask()` l'envoie (en retirant la
  précédente), `.cancel()` la retire, sans effet si elle n'est pas posée ; l'action du bouton
  choisi est appelée (fonction simple ou async) et la notification retirée. Au rechargement des automatisations,
  les questions en attente sont retirées.
- **Application** : `@app_start` appelle une fonction async au démarrage, automatisations chargées
  et avant la connexion des équipements (aussi au rechargement complet, `devices/`) ;
  `@app_reload` au rechargement des seules automatisations. Une variable annotée
  `KeepOnReload` garde sa valeur au rechargement des automatisations ; au démarrage, elle prend
  celle écrite dans le script. Renommée ou supprimée : oubliée ; fichier en erreur : ses valeurs
  attendent le rechargement suivant. Les minuteurs ne sont pas gardés.

```python
presence: KeepOnReload = None             # None au démarrage, reprise au rechargement
demarrage = Timer(5 * 60, absent)

@app_start
async def start():
    demarrage.start()                     # au démarrage seulement, pas au rechargement
```
- Un fichier qui échoue au chargement (erreur de syntaxe, import faux…) est déchargé en entier,
  y compris les abonnements faits avant l'erreur ; l'erreur est journalisée et les autres
  fichiers se chargent normalement.

## Journaux

- Système (pilotes, connexions, serveur, moteur d'automatisation) : console + `temp/system.log`.
- Scripts (`automations/*.py`) : `temp/automations.log` seulement, jamais dans la console.

Un script se journalise avec `log` (fourni par `from core.automation import *`) : chaque ligne
indique le fichier du script, ex. `presence : porte ouverte : True`.

## Secrets

Chiffrés dans `habctrl.toml` avec la clé `[paths] key` (par défaut `../habctrl.key`). Secret
illisible : erreur au journal, datalog ou notifications désactivés, le reste fonctionne.

```toml
[firebase]                # base et compte de service du datalog
url = "https://<base>.firebaseio.com"
client_email = "…"
token_uri = "https://oauth2.googleapis.com/token"
private_key = "…"         # chiffré

[ntfy]                    # topics des notifications
notify = "…"              # chiffré
reply = "…"               # chiffré
```

Chiffrer une valeur (la coller, puis Entrée et Ctrl+D), depuis HabController :
```bash
.venv/bin/python -c "import sys; from core import KEY_FILE, Fernet; print(Fernet(KEY_FILE.read_text().strip()).encrypt(sys.stdin.read().strip().encode()).decode())"
```

## Datalog

Historique des valeurs dans Firebase (Realtime Database). Schéma :
`<chemin>/<horodatage ms> : valeur`. Deux sources :

- la table `[devices.<id>]` de `datalog.toml` : attributs d'équipements enregistrés à
  chaque changement, sous `devices/<id>/<attribut>` (le « . » devient « / » : `zone.Global` →
  `devices/fp2/zone/Global`) ;
- `record(chemin, valeur)` depuis une automatisation, pour tout le reste :

```python
from core.datalog import record

record("deshum/dewPoint", 12.4)                  # horodaté maintenant
record("deshum/dewPoint", 12.4, at=event.time)   # horodaté à l'événement
```

Réglages (`datalog.toml` à la racine de HabConfig, rechargeable seul) :

```toml
retention = "30d"                              # par défaut ; unités h, d, y

[devices.prise_salon]
on = {}                                        # à chaque changement
active_power = { hysteresis = 5, retention = "1y" }

[purge]                                        # rétention des chemins de record()
"deshum/dewPoint" = "18d"
```

- L'hystérésis ne s'applique qu'aux nombres : une valeur n'est enregistrée que si elle s'écarte
  d'au moins `hysteresis` de la dernière enregistrée.
- Un équipement injoignable n'enregistre rien.
- Un attribut qui ne sera jamais reçu (inconnu du pilote, non suivi dans `reports`, absent de
  l'appareil, zone absente du `zonemapping` du FP2) est signalé une fois les appareils
  rattachés.
- Envoi immédiat en tâche de fond ; sans réseau, la valeur est perdue (journalisé).
- Une fois par jour, les valeurs plus vieilles que leur rétention sont supprimées.
- Datalog non configuré : pas d'historique, les graphiques signalent l'erreur.

## Commandes

`dashboard/screens.toml` liste les blocs de la page Commandes :

```toml
[[blocks]]
device = "filament"
title = "Filament Temp&Hum"   # par défaut : l'id de l'équipement
```

Le widget suit le type de l'équipement : capteur (capteurs Zigbee), FP2 (une pastille par zone, jaune si occupée, grise sinon, et la luminosité), prise (marche/arrêt
et mesures), lampe (marche/arrêt, puis intensité, température et couleur si suivies), marche/
arrêt (TV, WLED, afficheur RGB), aspirateur (dernier nettoyage et commandes). Un widget affiche toutes les mesures suivies de l'équipement (`tracked`), vides
tant qu'aucune valeur n'est reçue ; une mesure non suivie (`disabled`) ou absente de l'appareil
n'apparaît pas. Tant que l'équipement n'est pas prêt (appareil Zigbee pas encore rattaché), le
bloc n'a que son titre.

## Graphiques

Chaque fichier `.toml` de `dashboard/charts/` est un onglet du menu, entre Commandes et
Administration, d'adresse `/graphiques/<nom>`. Ordre : celui des noms de fichier ; `<nom>` : le
nom du fichier sans son préfixe de tri (`1-climat.toml` : `climat`). En tête du fichier,
réglages de départ de l'onglet (ensuite modifiables sur la page, et gardés quand on change
d'onglet) : `title` (par défaut `<nom>`), `duration` (une durée de la liste de la page, ex. `"1 h"`,
`"1 semaine"` ; par défaut ou inconnue : `"1 jour"`), `direct` (`true` : Direct coché ; par
défaut `false`). Puis ses graphiques :

```toml
title = "Climat"
duration = "1 semaine"
direct = false

[[charts]]
title = "Room device"
series = [
  { path = "devices/room_device/active_power", label = "Puissance", unit = "W" },
  { path = "devices/prise_salon/on", label = "Allumée", type = "bool" },
]
```

`path` est un chemin du datalog. `type` : `number` (par défaut, courbe) ou `bool` (bande
allumé / éteint sous la courbe) ou `state` (valeur texte, en escalier ; `states` : les valeurs
possibles, du bas vers le haut, ex. `["Absent", "Présent"]` ; autres valeurs ignorées). `step = true` : courbe en escalier (valeur tenue jusqu'au
changement suivant, ex. un état numéroté). Les séries de même `unit` partagent un axe. Dossier absent :
aucun graphique.

## Appairage : déroulé et fichiers

Déroulé et nettoyage des appareils Zigbee inutilisés : voir `README.md`.

- **HomeKit** : la découverte mDNS écoute pendant la durée choisie ; les accessoires déjà
  appairés sont ignorés (les réinitialiser pour les appairer). L'accessoire est reconnu par son
  identifiant HomeKit (ex. après une réinitialisation). Le code HomeKit (XXX-XX-XXX) est saisi
  masqué. L'appairage est enregistré dans `pairing/homekit/<id>.json` (droits 600) : dans `hap`, les
  clés d'appairage d'aiohomekit, à ne pas modifier ; dans `info`, ce que l'accessoire annonce
  (fabricant, modèle, n° de série, firmware…). Il est portable : l'adresse IP enregistrée est
  ignorée, elle est résolue par mDNS à chaque connexion. Copié sur une nouvelle installation, il reste
  valable tant que l'accessoire n'a pas été réinitialisé.
- **Zigbee** : le réseau est ouvert pendant la durée choisie : mettre l'équipement en mode
  appairage (souvent un appui long). Le premier équipement qui termine son interview est
  retenu ; il est reconnu par son IEEE. Le réseau (clés, canal) est mémorisé dans la clé USB.
  La base zigpy (équipements, interview, sauvegardes du réseau pour le reconstruire sur une
  nouvelle clé) est de la configuration : zigpy l'utilise dans `temp/`, une copie cohérente est
  gardée dans `pairing/zigbee.db`, écrite après chaque appairage et reprise au démarrage si
  `temp/` est vide. Changer de clé avec une copie ancienne peut obliger à réappairer les
  équipements : le compteur de trames du réseau, sauvegardé avec, a avancé depuis.

## États et commandes par type d'équipement

Commun à tous (`Device`) : `connected` (bool). Quand `connected` vaut `False`, les autres attributs
disparaissent de l'état et se lisent `None`. Tous les attributs sont en lecture seule.

Dans une automatisation :

```python
salon.set_brightness(50, transition=2000)    # action en tâche de fond ; transition en ms
if prise_salon.on: ...                       # lecture de l'état
```

Les équipements Zigbee se déclarent avec l'adresse IEEE de leur appareil (`ieee="…"`, premier
argument) ; les équipements HomeKit sans adresse : le lien avec l'appareil physique est enregistré
dans `pairing/`. Dans les deux cas, l'appairage écrit la déclaration.

Zigbee, valeurs suivies (`reports=`) : à chaque connexion, le pilote demande à l'appareil
d'envoyer de lui-même chaque valeur suivie, dès qu'elle varie d'au moins son écart (et au moins
toutes les 5 min à 12 h selon la valeur, intervalles fixés par le pilote). Chaque pilote a ses
valeurs par défaut (tableaux ci-dessous) ; la déclaration ne donne que ce qui change :

```python
prise_salon = Plug(ieee="…", reports={"active_power": 5, "energy": 0.1})
filament = Climate(ieee="…", reports={"humidity": 0.2})
```

- un nombre : valeur suivie, avec cet écart en unité réelle (converti par le pilote) ;
- `True` : valeur suivie, sans écart réglable (tout-ou-rien, couleur) ;
- `None` : valeur non suivie, absente de l'état ; l'appareil reçoit l'ordre de ne plus
  l'envoyer (certains firmwares l'ignorent : le pilote l'écarte de toute façon).

Une clé inconnue du pilote, ou une valeur autre qu'un nombre, `True` ou `None`, est refusée
(signalée par l'éditeur, et au chargement). Un
attribut que l'appareil refuse d'envoyer est signalé dans le journal à sa configuration.

### Ampoules — `yeelight`, `zigbee.light`

```python
salon = YeelightBulb(host="192.168.1.110")   # port=55443, transition=300
plafonnier = Light(ieee="00:17:88:01:08:b6:48:b3")  # Zigbee ; transition=300
```

Interface commune (`core/light.py`, classe `TypeLight`, fille de `TypeSwitch`) : une
automatisation écrite pour une ampoule marche avec l'autre.

| Attribut      | Type                      | Signification                          |
|---------------|---------------------------|----------------------------------------|
| `on`          | bool                      | allumée                                |
| `brightness`  | int, 1 à 100 (%)          | intensité                              |
| `color_temp`  | int, Kelvin (~1700–6500)  | température de blanc                   |
| `rgb`         | str, `"#rrggbb"`          | couleur                                |
| `rgb_capable` | bool                      | couleur prise en charge (le pilote le renseigne) |

Actions, en tâche de fond :

| Action                                                  | Effet                       |
|---------------------------------------------------------|-----------------------------|
| `switch(on, transition=None)`                           | allume ou éteint            |
| `toggle(transition=None)`                               | inverse allumé / éteint     |
| `set_brightness(brightness, transition=None)`           | règle l'intensité           |
| `set_color_temp(color_temp, brightness=None, transition=None)` | allume en blanc      |
| `set_rgb(rgb, brightness=None, transition=None)`        | allume en couleur           |

Règles :
- régler l'intensité, le blanc ou la couleur allume l'ampoule éteinte ;
- `set_rgb` sur une ampoule sans couleur (`rgb_capable` faux) : avertissement au journal, rien
  n'est envoyé ; un réglage que l'ampoule n'a pas est refusé (journalisé, rien d'autre ne
  s'arrête).

Transition : celle passée à la commande, sinon `transition=` de la déclaration
(300 ms par défaut) ; 0 = immédiat.

Yeelight : `set_rgb` et `set_color_temp` avec intensité partent en un seul message. Zigbee : deux commandes
(intensité puis réglage) ; les réglages de couleur sont ceux que l'ampoule déclare à
l'appairage (`color_capabilities` ; non lu : tout est supposé présent) ; le `rgb` relu est
approché, à pleine intensité (l'ampoule donne sa couleur en coordonnées xy) ; transition au
dixième de seconde près.

Valeurs suivies (`reports=`, Zigbee seulement) :

| Code         | Par défaut | Écart par défaut | Unité |
|--------------|------------|------------------|-------|
| `on`         | ✓          | —                | —     |
| `brightness` | ✓          | 1                | %     |
| `color_temp` | ✓          | — (fixe)         | —     |
| `rgb`        | ✓          | — (fixe)         | —     |

### Prise Zigbee — `zigbee.plug`

```python
prise_salon = Plug(ieee="a4:c1:38:d6:d7:c6:db:f6")
```

| Attribut       | Type             |
|----------------|------------------|
| `on`           | bool             |
| `active_power` | float, W         |
| `voltage`      | float, V         |
| `current`      | float, A         |
| `energy`       | float, kWh cumul |

Actions : `switch(on)`, `toggle()`.

Les mesures sont envoyées spontanément par la prise, et n'apparaissent que si elles sont
suivies et que le modèle les fournit (clusters 0x0b04, 0x0702). Une lecture toutes les 5 min
vérifie seulement que la prise répond encore.

Valeurs suivies (`reports=`) :

| Code           | Par défaut | Écart par défaut | Unité |
|----------------|------------|------------------|-------|
| `on`           | ✓          | —                | —     |
| `active_power` | ✓          | 1                | W     |
| `voltage`      | —          | —                | V     |
| `current`      | —          | —                | A     |
| `energy`       | —          | —                | kWh   |

### Capteurs Zigbee sur pile — `zigbee.climate`, `zigbee.motion`, `zigbee.contact`

```python
meteo_salon = Climate(ieee="00:15:8d:00:04:aa:e1:a9")
presence_entree = Motion(ieee="00:15:8d:00:05:12:34:56")
porte_entree = Contact(ieee="00:15:8d:00:05:65:43:21")
```

| Pilote    | Attribut      | Type                    |
|-----------|---------------|-------------------------|
| `climate` | `temperature` | float, °C               |
|           | `humidity`    | float, %                |
|           | `pressure`    | float, hPa              |
| `motion`  | `presence`    | bool                    |
|           | `illuminance` | int, lux                |
| `contact` | `open`        | bool                    |
| tous      | `battery`     | int, %                  |

Valeurs suivies (`reports=`) : chaque pilote ne demande que ses propres attributs, et
`battery`.

| Pilote    | Code          | Par défaut | Écart par défaut | Unité                  |
|-----------|---------------|------------|------------------|------------------------|
| `climate` | `temperature` | ✓          | 0,1              | °C                     |
|           | `humidity`    | ✓          | 1                | %                      |
|           | `pressure`    | —          | —                | hPa                    |
| `motion`  | `presence`    | ✓          | —                | —                      |
|           | `illuminance` | ✓          | 2                | % (écart relatif)      |
| `contact` | `open`        | ✓          | —                | — (envoyé de lui-même) |
| tous      | `battery`     | ✓          | 1                | %                      |

Lecture seule, n'apparaissent que si l'appareil les envoie. L'appareil n'est jamais
interrogé (il dort) : joignable dès son premier message ; après un redémarrage, une valeur
reste absente (None) tant qu'il ne l'a pas envoyée. Un détecteur qui n'envoie jamais « plus
personne » (Xiaomi) est remis à faux par son correctif zha-quirks après un délai.

### Bouton Zigbee — `zigbee.button`

```python
bouton_lit = Button(ieee="00:15:8d:00:04:01:94:be")
```

Seulement `battery` dans l'état. Chaque appui déclenche `event_action`, nommé par le correctif
zha-quirks de l'appareil, avec sa valeur éventuelle :

| Appareil       | Événements                                          |
|----------------|-----------------------------------------------------|
| Xiaomi b1acn01 | `single`, `double`, `hold`, `release`               |
| Xiaomi rond    | `click` (valeur : type d'appui)                     |
| cube           | `flip`, `rotate_right`… (valeur : détails, dont l'angle) |
| Hue Dimmer     | `on_press`, `off_long_press`…                       |

```python
@bouton_lit.event_action
async def lumiere(event: EventAction):    # event.action : nom, event.value : valeur (ex. angle du cube)
    if event.action == "double":
        salon.toggle()
```

### Capteur de présence Aqara FP2 — `homekit.fp2`

```python
fp2 = FP2(zonemapping={0: "Global", 1: "salon"})
```

| Attribut                            | Type            | Lecture | Commande |
|-------------------------------------|-----------------|---------|----------|
| `zones.<alias>` ou `zones[<index>]` | bool (présence) | ✓       | —        |
| `present`                           | bool (une zone occupée, Global compris) | ✓ | — |
| `illuminance`                       | float, lux      | ✓       | —        |

Chaque zone est repérée par son « Sensor Index » (caractéristique Aqara), comme dans
node-red-contrib-fp2 ; l'index 0 est la présence globale. `zonemapping` donne un alias aux
index : `fp2.zones.salon` ou `fp2.zones[1]` (l'index est traduit en alias s'il en a un) ; sans
alias : `fp2.zones[3]`. Un alias absent de `zonemapping` (faute de frappe) lève `AttributeError`. Nom dans l'état et le datalog : `zone.<alias>`. Déclencheur :
`@fp2.event_zone`, `event.zonename` est l'alias de la zone, ou son index (`"3"`) si elle n'en a
pas. `@fp2.event_present` : présent dès la première zone occupée (Global arrive 1 s après),
absent quand Global s'éteint. Capteur : toute commande est refusée.

### TV Samsung d'avant 2016 — `samsung`

Ex. UE55ES7000, système Orsay, protocole « legacy ».

```python
tv = SamsungTV(host="192.168.1.104")   # port=55000
```

| Attribut | Type |
|----------|------|
| `on`     | bool |

Action : `switch(False)` (extinction) ; `switch(True)` est refusé (journalisé).

`connected` et `on` reflètent la connexion TCP permanente à la TV : éteinte, elle la coupe
(sinon le keepalive TCP le détecte) ; une nouvelle tentative a lieu toutes les `retry`
secondes. L'allumer par le réseau est impossible sur ces modèles. À la première connexion,
accepter « HabController » sur l'écran de la TV : elle s'en souvient.

### WLED — `wled`

```python
ruban = WLED(host="192.168.1.120")   # port=80
```

| Attribut | Type |
|----------|------|
| `on`     | bool |

Actions : `switch(on)`, `toggle()`.

Connexion WebSocket permanente (`/ws`) : le WLED envoie son état à chaque changement, même
venu d'ailleurs (appli, bouton). Coupée, une nouvelle tentative a lieu toutes les `retry`
secondes.

### Aspirateur Roborock — `roborock`

```python
aspirateur = Roborock(host="192.168.1.116", token="…")   # token : voir token-roborock.md
```

| Attribut     | Type | Signification                                                    |
|--------------|------|------------------------------------------------------------------|
| `last_clean` | dict | dernier nettoyage : start, area (m²), duration (min), complete   |

Actions : `clean()`, `pause()`, `home()`, `refresh()` (relit `last_clean`). Requêtes, à attendre
(`await`) : `history()` (nettoyages gardés par le robot), `last_complete()` (début du dernier
nettoyage terminé, None s'il n'y en a pas) ; robot injoignable : `DeviceError`. Toutes les
heures, les plages de nettoyage sont enregistrées dans le datalog (`devices/<id>/on` : true au
début, false à la fin). Pas de connexion suivie : `connected` reste vide.

### Afficheur RGB — `esp32matrix`

```python
matrice = RGBMatrix(host="192.168.1.130")   # port=5000, ping=10
```

| Attribut  | Type | Signification                                  |
|-----------|------|------------------------------------------------|
| `on`      | bool | allumé                                         |
| `auto`    | bool | enchaînement des animations (False : pause)    |
| `pattern` | str  | animation affichée                             |

Actions : `switch(on)`, `toggle()`, `set_auto(auto)` (False : reste sur l'animation),
`next_pattern()`, `previous_pattern()`. Éteint : écran noir et animations suspendues, l'ESP32 reste
joignable. Widget `matrix` : marche/arrêt, nom de l'animation, précédente / pause / suivante.

Connexion TCP permanente (une commande texte par ligne, projet ESP32RGBMatrix) : l'afficheur
envoie `state on=0|1 auto=0|1 pattern="Nom"` à la connexion puis à chaque changement, même venu de sa console série.
Sans message pendant `ping` secondes, un `ping` est envoyé ; sans réponse, la connexion est
coupée. Coupée, une nouvelle tentative a lieu toutes les `retry` secondes.
