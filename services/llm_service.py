import json
import logging
import re
import time
import urllib.error
import urllib.request
import http.client
import ollama

from config import settings
from schemas.extraction import DetailsComplementairesLLM, DonneesExtraitesLLM, PiecesAFournirLLM

logger = logging.getLogger(__name__)

CONSIGNE = """Tu es un assistant qui extrait des informations d'un cahier des charges de marche public marocain (en francais et/ou en arabe).

Regles strictes :
- Reponds uniquement avec un JSON valide avec ces cles exactes : {"budget_estime": number|null, "devise": "MAD"|"EUR"|null, "delai_valeur": int|null, "delai_unite": "jours"|"semaines"|"mois"|null, "caution_provisoire": number|null, "caution_definitive_pourcentage": number|null, "caution_definitive_montant": number|null}.
- Les montants sont des nombres, sans espaces ni devise (1 200 000,00 devient 1200000).
- N'invente jamais une valeur. Si absent, mets null. Aucun calcul.
- budget_estime : montant estimatif du marche ("montant estimatif", "estimation du maitre d'ouvrage", "التقدير المالي").
- caution_provisoire : "caution provisoire", "cautionnement provisoire", "الكفالة المؤقتة".
- Caution definitive : "caution definitive", "cautionnement definitif", "الكفالة النهائية".
- Delai d'execution : nombre et unite ("jours", "semaines", "mois") tels qu'ecrits ("أجل التنفيذ"). Ne prends pas le delai de garantie ou de validite des offres.
- Devise : "dirhams", "DH", "MAD", "درهم" -> "MAD" ; "euros", "أورو" -> "EUR"."""

EXEMPLE_TEXTE = """## Article 7 : Estimation et garanties
L'estimation des travaux etablie par le maitre d'ouvrage s'eleve a 4 000 000,00 DH TTC.
Le delai de realisation est de dix-huit (18) mois.
Le cautionnement provisoire est fixe a 50 000,00 DH.
Le cautionnement definitif est egal a 3 % du montant initial du marche."""

EXEMPLE_JSON = {
    "budget_estime": 4000000,
    "devise": "MAD",
    "delai_valeur": 18,
    "delai_unite": "mois",
    "caution_provisoire": 50000,
    "caution_definitive_pourcentage": 3,
    "caution_definitive_montant": None,
}

CONSIGNE_DETAILS = """Extrais les infos administratives et techniques de ce cahier des charges marocain en JSON avec ces cles exactes (mets null si absent, n'invente rien) :
{"description_marche": str|null, "maitre_ouvrage": str|null, "conditions_participation": [str]|null, "qualifications_exigees": [str]|null, "references_exigees": [str]|null, "exigences_techniques": [str]|null, "moyens_humains_exiges": [str]|null, "moyens_materiels_exiges": [str]|null, "livrables_attendus": [str]|null, "criteres_evaluation": [str]|null, "modalites_paiement": str|null, "modalites_depot": str|null, "date_visite_lieux": str|null, "penalites_retard": str|null}"""

CONSIGNE_PIECES = """Extrais UNIQUEMENT les pieces et documents a fournir (Dossier Administratif, Dossier Technique, Offre Financiere) depuis ce Reglement de Consultation marocain en JSON avec ces cles exactes (mets null si absent, n'invente rien) :
{"dossier_administratif": [str]|null, "dossier_technique": [str]|null, "offre_financiere": [str]|null}"""


def get_ollama_client() -> ollama.Client:
    return ollama.Client(host=settings.OLLAMA_HOST)


def verifier_sante_ollama() -> None:
    if getattr(settings, "GROQ_API_KEY", ""):
        return
    get_ollama_client().list()


def _appeler_groq(messages: list[dict]) -> str:
    """Appel à l'API Groq en mode JSON strict avec gestion TPM et reconnexion réseau."""
    payload = json.dumps({
        "model": getattr(settings, "GROQ_MODEL", "openai/gpt-oss-20b"),
        "messages": messages,
        "temperature": 0,
        "max_completion_tokens": 2048,
        "reasoning_effort": "low",
        "response_format": {"type": "json_object"},
    }).encode("utf-8")

    for tentative in range(4):
        req = urllib.request.Request(
            "https://api.groq.com/openai/v1/chat/completions",
            data=payload,
            headers={
                "Authorization": f"Bearer {settings.GROQ_API_KEY}",
                "Content-Type": "application/json",
                "User-Agent": "Safqati/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore")
            if e.code == 429 and tentative < 3:
                m = re.search(r"try again in\s+([0-9.]+)s", detail)
                attente = float(m.group(1)) + 1.0 if m else 13.0
                logger.info("Groq TPM atteint, pause de %.1fs avant reprise...", attente)
                time.sleep(attente)
                continue
            if e.code == 400 and "json_validate_failed" in detail and tentative < 2:
                time.sleep(1.0)
                continue
            raise RuntimeError(f"Groq HTTP {e.code}: {detail}") from e
        except (http.client.RemoteDisconnected, urllib.error.URLError, TimeoutError, ConnectionResetError) as e:
            if tentative < 3:
                logger.info("Coupure réseau Groq (%s), nouvelle tentative dans 2s...", e)
                time.sleep(2.0)
                continue
            raise

def _executer_llm(messages: list[dict], schema: dict, num_ctx: int = 4096) -> str:
    """Utilise Groq si la clé API est configurée, sinon bascule sur Ollama local."""
    if getattr(settings, "GROQ_API_KEY", ""):
        try:
            return _appeler_groq(messages)
        except Exception as e:
            logger.warning("Groq indisponible (%s), bascule sur Ollama local.", e)

    client = get_ollama_client()
    reponse = client.chat(
        model=settings.OLLAMA_MODEL,
        messages=messages,
        format=schema,
        keep_alive="15m",
        options={"temperature": 0, "num_ctx": num_ctx},
    )
    return reponse["message"]["content"]


def appeler_llm(texte: str) -> str:
    messages = [
        {"role": "system", "content": CONSIGNE},
        {"role": "user", "content": f"Voici un extrait du cahier des charges :\n\n{EXEMPLE_TEXTE}"},
        {"role": "assistant", "content": json.dumps(EXEMPLE_JSON)},
        {"role": "user", "content": f"Voici un extrait du cahier des charges :\n\n{texte}"},
    ]
    return _executer_llm(messages, DonneesExtraitesLLM.model_json_schema(), num_ctx=8192)


def appeler_llm_details(texte: str) -> str:
    messages = [
        {"role": "system", "content": CONSIGNE_DETAILS},
        {"role": "user", "content": f"Extrais les informations presentes dans ce cahier des charges :\n\n{texte}"},
    ]
    return _executer_llm(messages, DetailsComplementairesLLM.model_json_schema(), num_ctx=4096)


def appeler_llm_pieces(texte: str) -> str:
    messages = [
        {"role": "system", "content": CONSIGNE_PIECES},
        {"role": "user", "content": f"Voici l'extrait du Reglement de Consultation :\n\n{texte}"},
    ]
    return _executer_llm(messages, PiecesAFournirLLM.model_json_schema(), num_ctx=4096)