"""A stand-in for Anki with the AnkiConnect add-on, on a free local port.

It copies the add-on's behaviour that the loader depends on: only the first field is checked for duplicates,
unknown field names are ignored, addNotes adds all or nothing, and an update to a note that is open in the card
browser is silently lost.
"""
import copy
import json
import re
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WRITES = ("createDeck", "createModel", "updateModelTemplates", "updateModelStyling", "addNotes", "updateNoteFields",
          "setDeckConfigId", "cloneDeckConfigId", "saveDeckConfig")
DEFAULT_CONFIG = {"id": 1, "name": "Default", "new": {"order": 1, "perDay": 20}, "newGatherPriority": 0,
                  "newSortOrder": 0, "maxTaken": 60}


class Anki:
    def __init__(self):
        self.profile = "student"
        self.key = None
        self.models = {}
        self.decks = {"Default": 1}  # name -> config id
        self.configs = {1: copy.deepcopy(DEFAULT_CONFIG)}
        self.notes = {}  # noteId -> {model, fields, tags, cards}
        self.cards = {}  # cardId -> deck name
        self.open_notes = set()  # open in the card browser
        self.marks = {}  # cardId -> {suspended, flag, lapses}
        self.actions = []
        self.exports = []  # (deck, path, includeSched)
        self.export_fails = False
        self.normalise = False  # rewrite HTML on save, as Anki and its editor may
        self.drop_after_add = None  # the n-th addNotes is done, then the connection dies
        self.adds = 0
        self._next = 1000

    # --- helpers for the tests ------------------------------------------------------------------

    def writes(self):
        return [name for name, _ in self.actions if name in WRITES]

    def by_id(self, card_id):
        return next((nid for nid, n in self.notes.items() if n["fields"].get("ID", "").split("<br>")[0] == card_id), None)

    def deck_of(self, card_id):
        return self.cards[self.notes[self.by_id(card_id)]["cards"][0]]

    def delete(self, card_id):
        for cid in self.notes.pop(self.by_id(card_id))["cards"]:
            del self.cards[cid]

    def move(self, card_id, deck):
        self.createDeck(deck)
        for cid in self.notes[self.by_id(card_id)]["cards"]:
            self.cards[cid] = deck

    # --- the add-on -----------------------------------------------------------------------------

    def _id(self):
        self._next += 1
        return self._next

    def _saved(self, value):
        if not self.normalise:
            return value
        value = unicodedata.normalize("NFC", value).replace("&nbsp;", "\u00a0").replace("&#123;", "{")
        return value.replace("><", ">\n<") + ("<br>" if value else "")

    def version(self):
        return 6

    def getActiveProfile(self):
        return self.profile

    def deckNames(self):
        return list(self.decks)

    def _deck(self, deck):
        """The stored name of a deck: Anki ignores case in deck names."""
        return next((name for name in self.decks if name.casefold() == deck.casefold()), None)

    def createDeck(self, deck):
        name = None
        for part in deck.split("::"):
            wanted = f"{name}::{part}" if name else part
            name = self._deck(wanted) or wanted
            self.decks.setdefault(name, 1)
        return list(self.decks).index(name) + 1

    def modelNames(self):
        return list(self.models)

    def _model(self, name):
        if name not in self.models:
            raise Exception(f"model was not found: {name}")
        return self.models[name]

    def createModel(self, modelName, inOrderFields, cardTemplates, css=None, isCloze=False):
        if modelName in self.models:
            raise Exception("Model name already exists")
        self.models[modelName] = {"fields": list(inOrderFields), "css": css,
                                  "templates": {t["Name"]: {"Front": t["Front"], "Back": t["Back"]}
                                                for t in cardTemplates}}
        return {"name": modelName}

    def modelFieldNames(self, modelName):
        return list(self._model(modelName)["fields"])

    def modelTemplates(self, modelName):
        return copy.deepcopy(self._model(modelName)["templates"])

    def modelStyling(self, modelName):
        return {"css": self._model(modelName)["css"]}

    def updateModelTemplates(self, model):
        found = self._model(model["name"])["templates"]
        for name, template in found.items():
            sent = model["templates"].get(name) or {}
            template.update({side: sent[side] for side in ("Front", "Back") if sent.get(side)})

    def updateModelStyling(self, model):
        self._model(model["name"])["css"] = model["css"]

    def findNotes(self, query=""):
        query = query.strip('"')
        if query.startswith("tag:"):
            tag = query[4:]
            return [i for i, n in self.notes.items() if any(t == tag or t.startswith(tag + "::") for t in n["tags"])]
        if query.startswith("note:"):
            return [i for i, n in self.notes.items() if n["model"] == query[5:]]
        raise Exception(f"the stub does not know this search: {query}")

    def findCards(self, query=""):
        words = list(re.match(r'("[^"]*"|.*?)(?: (is:suspended|-flag:0|prop:lapses>=\d+))?$', query).groups())
        words = [w for w in words if w]
        test = {"is:suspended": lambda m: m.get("suspended"), "-flag:0": lambda m: m.get("flag")}
        if len(words) == 2 and words[1].startswith("prop:lapses>="):
            least = int(words[1].split(">=")[1])
            keep = lambda m: m.get("lapses", 0) >= least
        elif len(words) == 2:
            keep = test[words[1]]
        else:
            keep = None
        found = [c for i in self.findNotes(words[0]) for c in self.notes[i]["cards"]]
        return [c for c in found if keep is None or keep(self.marks.get(c, {}))]

    def notesInfo(self, notes):
        out = []
        for nid in notes:
            note = self.notes.get(nid)
            out.append({} if note is None else {
                "noteId": nid, "profile": self.profile, "modelName": note["model"], "tags": list(note["tags"]),
                "fields": {name: {"value": value, "order": i} for i, (name, value) in enumerate(note["fields"].items())},
                "cards": list(note["cards"])})
        return out

    def getDecks(self, cards):
        out = {}
        for cid in cards:
            out.setdefault(self.cards[cid], []).append(cid)
        return out

    def _make(self, note, batch):
        model = self._model(note["modelName"])
        if self._deck(note["deckName"]) is None:
            raise Exception(f"deck was not found: {note['deckName']}")
        fields = dict.fromkeys(model["fields"], "")
        for name, value in note["fields"].items():
            for known in fields:
                if name.lower() == known.lower():
                    fields[known] = value
                    break
        first = model["fields"][0]
        if not fields[first].strip():
            raise Exception("cannot create note because it is empty")
        others = [n for n in self.notes.values() if n["model"] == note["modelName"]] + batch
        if any(n["fields"][first] == fields[first] for n in others):
            raise Exception("cannot create note because it is a duplicate")
        return {"model": note["modelName"], "fields": fields, "tags": list(note.get("tags", []))}

    def canAddNotesWithErrorDetail(self, notes):
        out = []
        for note in notes:
            try:
                self._make(note, [])
                out.append({"canAdd": True})
            except Exception as exc:
                out.append({"canAdd": False, "error": str(exc)})
        return out

    def addNotes(self, notes):
        made, errors = [], []
        for note in notes:
            try:
                made.append((self._deck(note["deckName"]) or note["deckName"], self._make(note, [m for _, m in made])))
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            raise Exception(str(errors))
        ids = []
        for deck, note in made:
            note["fields"] = {k: self._saved(v) for k, v in note["fields"].items()}
            nid, cid = self._id(), self._id()
            note["cards"] = [cid]
            self.notes[nid] = note
            self.cards[cid] = deck
            ids.append(nid)
        return ids

    def updateNoteFields(self, note):
        found = self.notes[note["id"]]
        if note["id"] in self.open_notes:
            return None
        for name, value in note["fields"].items():
            if name in found["fields"]:
                found["fields"][name] = self._saved(value)

    def exportPackage(self, deck, path, includeSched=False):
        if deck not in self.decks or self.export_fails:
            return False
        Path(path).write_bytes(b"apkg")
        self.exports.append((deck, path, includeSched))
        return True

    def getDeckConfig(self, deck):
        if self._deck(deck) is None:
            return False
        return copy.deepcopy(self.configs.get(self.decks[self._deck(deck)], self.configs[1]))

    def cloneDeckConfigId(self, name, cloneFrom="1"):
        if int(cloneFrom) not in self.configs:
            return False
        new = self._id()
        self.configs[new] = dict(copy.deepcopy(self.configs[int(cloneFrom)]), id=new, name=name)
        return new

    def setDeckConfigId(self, decks, configId):
        if any(self._deck(deck) is None for deck in decks):
            return False
        for deck in decks:
            self.decks[self._deck(deck)] = int(configId)
        return True

    def saveDeckConfig(self, config):
        if int(config["id"]) not in self.configs:
            return False
        self.configs[int(config["id"])] = dict(config, id=int(config["id"]))
        return True


class Stub:
    def __init__(self):
        self.anki = anki = Anki()
        lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                action, params = request["action"], request.get("params", {})
                with lock:
                    anki.actions.append((action, params))
                    try:
                        if request.get("key") != anki.key:
                            raise Exception("valid api key must be provided")
                        method = None if action.startswith("_") else getattr(anki, action, None)
                        if method is None:
                            raise Exception("unsupported action")
                        reply = {"result": method(**params), "error": None}
                    except Exception as exc:
                        reply = {"result": None, "error": str(exc)}
                    if action == "addNotes":
                        anki.adds += 1
                        if anki.adds == anki.drop_after_add:
                            self.close_connection = True
                            return
                body = json.dumps(reply).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        assert self.server.server_port != 8765
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
