"""Pubblica un carosello tramite la Content Publishing API di Instagram (Graph API).

Le immagini devono essere raggiungibili da un URL pubblico: Instagram le scarica da lì.
"""
import json
import time
from datetime import datetime

from .config import env
from .graph import GraphError, call


def _post(path: str, **params) -> dict:
    return call("POST", path, **params)


def _gia_uscito(ig: str, edge: str, inizio: float, caption: str | None) -> str | None:
    """Cerca tra gli ultimi media dell'account uno pubblicato dopo `inizio` (e con la stessa
    didascalia, se data). Serve perché media_publish può dare errore anche quando il post è uscito."""
    time.sleep(15)
    # Le storie non hanno didascalia: chiedere il campo caption fa fallire la richiesta.
    campi = "id,timestamp" if edge == "stories" else "id,caption,timestamp"
    recenti = call("GET", f"{ig}/{edge}", fields=campi, limit=5).get("data", [])
    for m in recenti:
        quando = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
        if quando >= inizio - 60 and (caption is None or m.get("caption", "").strip()[:80] == caption.strip()[:80]):
            return m["id"]
    return None


def _publish(ig: str, container: str, edge: str, caption: str | None = None, attempts: int = 6) -> str:
    """media_publish a volte risponde #9007 "Media ID is not available" anche con il container
    FINISHED: Instagram non ha ancora finito di elaborarlo, basta riprovare poco dopo.
    Con altri errori (per esempio #4, limite di richieste) il post a volte esce lo stesso: prima di
    fallire controlla se è già sul profilo, così rilanciare il workflow non crea doppioni."""
    inizio = time.time()
    for i in range(attempts):
        try:
            return _post(f"{ig}/media_publish", creation_id=container)["id"]
        except GraphError as e:
            if "#9007" not in str(e) or i == attempts - 1:
                try:
                    trovato = _gia_uscito(ig, edge, inizio, caption)
                except GraphError:
                    trovato = None
                if trovato:
                    print(f"media_publish ha risposto {e}, ma il contenuto risulta pubblicato: {trovato}")
                    return trovato
                raise
            time.sleep(10)


def _wait_ready(container_id: str, attempts: int = 20) -> None:
    for _ in range(attempts):
        status = call("GET", container_id, fields="status_code").get("status_code")
        if status == "FINISHED":
            return
        if status == "ERROR":
            raise RuntimeError(f"Container {container_id} in errore")
        time.sleep(5)
    raise TimeoutError(f"Container {container_id} non pronto")


def publish_carousel(image_urls: list[str], caption: str) -> str:
    ig = env("IG_USER_ID", required=True).strip()
    if len(image_urls) == 1:
        container = _post(f"{ig}/media", image_url=image_urls[0], caption=caption)["id"]
    else:
        children = [_post(f"{ig}/media", image_url=u, is_carousel_item="true")["id"] for u in image_urls]
        for c in children:
            _wait_ready(c)
        container = _post(f"{ig}/media", media_type="CAROUSEL", children=",".join(children), caption=caption)["id"]
    _wait_ready(container)
    return _publish(ig, container, "media", caption)


def storia_dopo(dopo: float) -> str | None:
    """Id di una storia ancora visibile (le storie durano 24 ore) pubblicata dopo `dopo`, se c'è."""
    ig = env("IG_USER_ID", required=True).strip()
    for m in call("GET", f"{ig}/stories", fields="id,timestamp").get("data", []):
        if datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z").timestamp() >= dopo - 60:
            return m["id"]
    return None


def publish_story(image_url: str) -> str:
    """Pubblica una storia con un'immagine. L'API non permette di "ricondividere" un post con lo
    sticker nativo, quindi la storia è un'immagine nostra che rimanda al post.
    Subito dopo l'errore #4 sul post, media_publish della storia può rispondere #24 ("resource does
    not exist"): in quel caso aspetta, controlla che la storia non sia uscita e riprova una volta
    con un container nuovo."""
    ig = env("IG_USER_ID", required=True).strip()
    inizio = time.time()
    for tentativo in range(2):
        container = _post(f"{ig}/media", image_url=image_url, media_type="STORIES")["id"]
        _wait_ready(container)
        try:
            return _publish(ig, container, "stories")
        except GraphError as e:
            if tentativo == 1 or "#24" not in str(e):
                raise
            print(f"Storia non pubblicata ({e}): riprovo tra 60 secondi.")
            time.sleep(60)
            gia = storia_dopo(inizio)
            if gia:
                return gia


def publish_reel(video_url: str, caption: str, in_griglia: bool = False, prova: bool = False,
                 collaboratori: list[str] | None = None) -> str:
    """Di norma il Reel va solo nella sezione Reel (share_to_feed=false), per non doppiare il carosello
    nella griglia; nei giorni senza carosello va anche in griglia. I video richiedono più tempo delle immagini.
    prova=True: trial reel, mostrato solo a chi non segue la pagina; se va bene Instagram lo promuove da solo."""
    ig = env("IG_USER_ID", required=True).strip()
    extra = {"trial_params": json.dumps({"graduation_strategy": "SS_PERFORMANCE"})} if prova else {}
    if collaboratori:   # Reel in collaborazione: compare anche sui loro profili se accettano l'invito (max 3)
        extra["collaborators"] = json.dumps([c.lstrip("@") for c in collaboratori[:3]])
    container = _post(f"{ig}/media", media_type="REELS", video_url=video_url, caption=caption,
                      share_to_feed="true" if in_griglia or prova else "false", **extra)["id"]
    _wait_ready(container, attempts=72)
    return _publish(ig, container, "media", caption)
