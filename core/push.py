"""Notifications push Android par ntfy.sh (serveur public, sans compte). Deux topics aléatoires,
chiffrés dans [ntfy] de habctrl.toml : le nom d'un topic sert de mot de passe.
- notify : les notifications, à saisir dans l'appli ntfy (affiché dans l'Administration) ;
- reply : les boutons d'une question y publient « <question>:<n° du bouton> » ; HabController y
  est abonné et appelle l'action du bouton. Une question n'a qu'une réponse."""

import asyncio
import json
import logging
import secrets
import time
from collections.abc import Callable

import aiohttp

from core import secret
from core.base import Retry, describe, run_action, spawn_task

log = logging.getLogger(__name__)
__all__ = ["Question", "notify"]

SERVER = "https://ntfy.sh"
TIMEOUT = aiohttp.ClientTimeout(total=10)
STREAM_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_read=120)  # keepalive du serveur : 45 s
MAX_QUEUE = 10  # envois en attente ; au-delà, rejetés


class Question:
    """Notification à boutons (trois au plus), déclarée une fois comme un Timer : ask() l'envoie
    (en retirant la précédente), cancel() la retire du téléphone, sans effet si elle n'est pas
    posée. L'action du bouton choisi est appelée (fonction simple ou async)."""

    def __init__(self, text: str, buttons: dict[str, Callable | None]):
        if len(buttons) > 3:
            raise ValueError("push : trois boutons au plus")
        self.text = text
        self.buttons = buttons
        self.id: str | None = None  # sequence_id ntfy de la notification posée

    def ask(self) -> None:
        if _push:
            _push.ask(self)

    def cancel(self) -> None:
        if _push:
            _push.withdraw(self)


class Push:
    def __init__(self):
        self.topic, self.reply = secret("ntfy", "notify"), secret("ntfy", "reply")
        self.questions: dict[str, Question] = {}
        self._session: aiohttp.ClientSession | None = None
        self._listen_task: asyncio.Task | None = None
        self.queue: list[tuple[str, str, dict | None]] = []  # envois dans l'ordre d'appel
        self._sender: asyncio.Task | None = None  # hors de base.tasks : part même au rechargement

    async def start(self) -> None:
        self._session = aiohttp.ClientSession(timeout=TIMEOUT)
        self._listen_task = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        if self._listen_task:
            self._listen_task.cancel()
            await asyncio.gather(self._listen_task, return_exceptions=True)
        if self._sender:  # arrêt : la file en attente est abandonnée
            self._sender.cancel()
            await asyncio.gather(self._sender, return_exceptions=True)
        if self._session:
            await self._session.close()

    def publish(self, method: str, url: str, data: dict | None = None) -> None:
        if len(self.queue) >= MAX_QUEUE:
            log.warning("push : file pleine, envoi rejeté")
            return
        self.queue.append((method, url, data))
        if not self._sender or self._sender.done():
            self._sender = asyncio.create_task(self._send_queue())

    async def _send_queue(self) -> None:
        """Envoie la file dans l'ordre ; réseau coupé : réessaie (2 s doublé jusqu'à 1 min)."""
        assert self._session is not None, "Push.start() non appelé"
        retry, failing = Retry(), False
        while self.queue:
            method, url, data = self.queue[0]
            try:
                async with self._session.request(method, url, json=data) as response:
                    response.raise_for_status()
            except aiohttp.ClientResponseError as err:  # refusé par ntfy : réessayer ne sert à rien
                log.warning("push : envoi refusé (%s)", describe(err))
            except (aiohttp.ClientError, TimeoutError) as err:
                if not failing:
                    log.warning("push : envoi impossible (%s), nouvel essai", describe(err))
                failing = True
                await retry.wait()
                continue
            self.queue.pop(0)
        if failing:
            log.info("push : envoi rétabli")

    def delete(self, sequence_id: str) -> None:
        """Retire la notification du téléphone."""
        self.publish("DELETE", f"{SERVER}/{self.topic}/{sequence_id}")

    def notify(self, text: str, data: dict | None = None) -> None:
        self.publish("POST", SERVER, {"topic": self.topic, "message": text, **(data or {})})

    def ask(self, question: Question) -> None:
        self.withdraw(question)
        question.id = secrets.token_hex(8)  # sequence_id ntfy : permet de supprimer la notification
        self.questions[question.id] = question
        actions = [{"action": "http", "label": label, "url": f"{SERVER}/{self.reply}",
                    "body": f"{question.id}:{n}", "clear": True}
                   for n, label in enumerate(question.buttons)]
        self.notify(question.text, {"sequence_id": question.id, "actions": actions})

    def withdraw(self, question: Question) -> None:
        """Retire la question du téléphone si elle est posée."""
        if question.id and self.questions.pop(question.id, None):
            self.delete(question.id)
        question.id = None

    def answer(self, body: str) -> None:
        qid, _, n = body.partition(":")
        question = self.questions.pop(qid, None)
        actions = list(question.buttons.values()) if question else []
        if question is None or not n.isdigit() or int(n) >= len(actions):
            log.info("push : réponse ignorée (question retirée ou inconnue)")
            return
        question.id = None
        self.delete(qid)  # traitée : retirée de tous les appareils abonnés
        if action := actions[int(n)]:
            spawn_task(run_action(action, "push.réponse"), "push.réponse")

    async def _listen(self) -> None:
        """Abonnement au topic des réponses ; après une coupure, reprend au dernier message lu."""
        assert self._session is not None
        since, failing, retry = str(int(time.time())), False, Retry()
        while True:
            try:
                async with self._session.get(f"{SERVER}/{self.reply}/json", params={"since": since},
                                             timeout=STREAM_TIMEOUT) as response:
                    response.raise_for_status()
                    retry.reset()
                    if failing:
                        log.info("push : abonnement rétabli")
                        failing = False
                    async for line in response.content:
                        message = json.loads(line)
                        if message.get("event") == "message":
                            since = message["id"]
                            self.answer(message.get("message", ""))
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                if not failing:
                    log.warning("push : abonnement coupé (%s)", describe(err))
                failing = True
            await retry.wait()

    def forget(self) -> None:
        """Rechargement des automatisations : leurs questions en attente sont retirées."""
        for question in list(self.questions.values()):
            question.cancel()


_push: Push | None = None


def setup() -> Push | None:
    """None si les topics sont illisibles : notifications désactivées."""
    global _push
    try:
        _push = Push()
    except ValueError as err:
        log.error("Notifications désactivées : %s", err)
    return _push


def notify(text: str) -> None:
    """Notification simple sur le téléphone. Ne bloque pas."""
    if _push:
        _push.notify(text)


def forget() -> None:
    if _push:
        _push.forget()
