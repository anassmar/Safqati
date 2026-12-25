import re

from pydantic import ValidationError
from sqlalchemy.orm import Session

from models.tender import StatutDCE, TenderDocuments
from schemas.extraction import (
    DetailsComplementairesLLM,
    DonneesExtraites,
    DonneesExtraitesLLM,
    PiecesAFournirLLM,
)
from services.decoupage_service import (
    decouper,
    extraire_pages,
    filtrer_pertinents,
    normaliser_texte,
)
from services.llm_service import appeler_llm, appeler_llm_details, appeler_llm_pieces
from services.verification_service import trouver_source_motif, trouver_source_nombre, verifier

CHAMPS_CLES = ("budget_estime", "delai_valeur", "caution_provisoire")
CONTEXTES_CHAMPS = {
    "budget_estime": r"estim|budget|montant|تقدير|مبلغ",
    "caution_provisoire": r"provisoire|caution|كفالة|مؤقتة",
    "caution_definitive_montant": r"d[ée]finitif|d[ée]finitive|نهائية",
    "caution_definitive_pourcentage": r"d[ée]finitif|d[ée]finitive|نهائية|%",
}

CHAMPS_DETAILS = list(DetailsComplementairesLLM.model_fields.keys())


def detecter_devise(texte: str) -> str | None:
    t = normaliser_texte(texte).lower()
    if re.search(r"dirhams?|\bdhs?\b|\bmad\b|درهم|دراهم", t):
        return "MAD"
    if re.search(r"euros?|\beur\b|€|أورو|يورو", t):
        return "EUR"
    return None


def detecter_delai(texte: str) -> tuple[int, str] | None:
    t = normaliser_texte(texte).lower()
    m = re.search(r"d[ée]lai[^.]{0,200}?(\d+)\)?\s*(jours?|semaines?|mois)", t)
    if m:
        unite = {"jour": "jours", "semaine": "semaines", "mois": "mois"}[
            re.match(r"jour|semaine|mois", m.group(2)).group(0)
        ]
        return int(m.group(1)), unite

    m_ar = re.search(
        r"(?:أجل|اجل)\s+(?:التنفيذ|التسليم|الإنجاز|الانجاز)[^\n.]{0,80}?(\d+)\s*(يوم|يوما|أيام|ايام|أسبوع|اسبوع|أسابيع|اسابيع|شهر|شهرا|أشهر|اشهر)",
        t,
    )
    if m_ar:
        u = m_ar.group(2)
        if u in ("يوم", "يوما", "أيام", "ايام"):
            return int(m_ar.group(1)), "jours"
        if u in ("أسبوع", "اسبوع", "أسابيع", "اسابيع"):
            return int(m_ar.group(1)), "semaines"
        return int(m_ar.group(1)), "mois"
    return None


def completer(resultat: DonneesExtraites, texte: str) -> DonneesExtraites:
    a_un_montant = (
        resultat.budget_estime is not None
        or resultat.caution_provisoire is not None
        or resultat.caution_definitive_montant is not None
    )
    if resultat.devise is None and a_un_montant:
        resultat.devise = detecter_devise(texte)

    if resultat.delai_unite is None or resultat.delai_valeur is None:
        delai = detecter_delai(texte)
        if delai:
            if resultat.delai_valeur is None:
                resultat.delai_valeur = delai[0]
            if resultat.delai_unite is None:
                resultat.delai_unite = delai[1]
    return resultat


def fusionner(resultats: list[DonneesExtraites]) -> DonneesExtraites:
    """Pour chaque champ de l'extraction 1, garde la premiere valeur non nulle trouvee."""
    fusion = {}
    for champ in DonneesExtraitesLLM.model_fields:
        fusion[champ] = None
        for r in resultats:
            valeur = getattr(r, champ)
            if valeur is not None:
                fusion[champ] = valeur
                break
    return DonneesExtraites(**fusion)


def _suffisant(r: DonneesExtraites) -> bool:
    return all(getattr(r, c) is not None for c in CHAMPS_CLES)


def enrichir_sources(resultat: DonneesExtraites, texte: str) -> DonneesExtraites:
    """Rattache chaque champ extrait à son fichier, sa page source et son extrait."""
    pages = extraire_pages(texte)
    sources = {}

    for champ, contexte in CONTEXTES_CHAMPS.items():
        valeur = getattr(resultat, champ)
        if valeur is not None:
            src = trouver_source_nombre(valeur, pages, mot_cle_contexte=contexte)
            if src:
                sources[champ] = src

    if resultat.delai_valeur is not None and resultat.delai_unite is not None:
        unites_ar = {
            "jours": r"jours?|يوم|يوما|أيام|ايام",
            "semaines": r"semaines?|أسبوع|اسبوع|أسابيع|اسابيع",
            "mois": r"mois|شهر|شهرا|أشهر|اشهر",
        }[resultat.delai_unite]
        motif_delai = rf"(?:d[ée]lai|أجل|اجل)[^.\n]{{0,120}}?{resultat.delai_valeur}\)?\s*(?:{unites_ar})"
        src = trouver_source_motif(motif_delai, pages, flags=re.IGNORECASE)
        if not src:
            src = trouver_source_motif(
                rf"\b{resultat.delai_valeur}\)?\s*(?:{unites_ar})",
                pages,
                flags=re.IGNORECASE,
            )
        if src:
            sources["delai"] = src

    if resultat.devise is not None:
        motif_devise = (
            r"dirhams?|\bdhs?\b|\bmad\b|درهم|دراهم"
            if resultat.devise == "MAD"
            else r"euros?|\beur\b|€|أورو|يورو"
        )
        src = trouver_source_motif(motif_devise, pages, flags=re.IGNORECASE)
        if src:
            sources["devise"] = src

    resultat.sources = sources
    return resultat


def extraire_morceau(texte: str, tentatives: int = 2) -> DonneesExtraites:
    derniere_erreur = None
    for _ in range(tentatives):
        brut = appeler_llm(texte)
        try:
            fin = DonneesExtraitesLLM.model_validate_json(brut)
            return DonneesExtraites(**fin.model_dump())
        except ValidationError as e:
            derniere_erreur = e
    raise ValueError(f"Extraction invalide apres {tentatives} essais : {derniere_erreur}")


def completer_details_complementaires(resultat: DonneesExtraites, texte: str) -> DonneesExtraites:
    """Extraction 2 : ajoute les clauses administratives/techniques sans impacter l'Extraction 1."""
    try:
        morceaux = decouper(texte)
        if len(morceaux) > 1:
            morceaux = filtrer_pertinents(morceaux)

        details_list: list[DetailsComplementairesLLM] = []
        for morceau in morceaux[:2]:
            try:
                brut = appeler_llm_details(morceau)
                details_list.append(DetailsComplementairesLLM.model_validate_json(brut))
            except Exception:
                continue

        for champ in CHAMPS_DETAILS:
            valeurs = [getattr(d, champ) for d in details_list if getattr(d, champ)]
            if not valeurs:
                continue
            if isinstance(valeurs[0], list):
                combine, vus = [], set()
                for sous_liste in valeurs:
                    for item in sous_liste:
                        cle = item.strip().lower()
                        if cle and cle not in vus:
                            vus.add(cle)
                            combine.append(item.strip())
                setattr(resultat, champ, combine or None)
            else:
                setattr(resultat, champ, valeurs[0])

        pages = extraire_pages(texte)
        for champ in CHAMPS_DETAILS:
            val = getattr(resultat, champ)
            if not val:
                continue
            cible = val[0] if isinstance(val, list) else val
            mots = [re.escape(m) for m in re.findall(r"\w{4,}", cible)][:4]
            if mots:
                motif = r".{0,40}".join(mots)
                src = trouver_source_motif(motif, pages, flags=re.IGNORECASE | re.DOTALL)
                if src:
                    resultat.sources[champ] = src
    except Exception:
        pass
    return resultat


def extraire_pieces_a_fournir(resultat: DonneesExtraites, texte: str) -> DonneesExtraites:
    """Extraction 3 : extrait uniquement la fenêtre contenant l'Article 7 / les pièces du RC."""
    try:
        # Cherche directement la section Article 7 ou Dossier administratif dans le texte complet
        m = re.search(
            r"(?:article\s*7\b|pi[èe]ces\s+(?:justificatives|à\s+fournir)|dossier\s+administratif|الملف\s+الإداري)",
            texte,
            re.IGNORECASE,
        )
        if m:
            debut = max(0, m.start() - 400)
            extrait_pieces = texte[debut : debut + 6000]
        else:
            morceaux = decouper(texte)
            extrait_pieces = "\n\n".join(morceaux[:2])[:6000]

        brut = appeler_llm_pieces(extrait_pieces)
        pieces = PiecesAFournirLLM.model_validate_json(brut)

        def dedup(lst: list[str] | None) -> list[str] | None:
            if not lst:
                return None
            vus, out = set(), []
            for x in lst:
                k = str(x).strip().lower()
                if k and k not in vus:
                    vus.add(k)
                    out.append(str(x).strip())
            return out or None

        resultat.dossier_administratif = dedup(pieces.dossier_administratif)
        resultat.dossier_technique = dedup(pieces.dossier_technique)
        resultat.offre_financiere = dedup(pieces.offre_financiere)

        toutes = (
            (resultat.dossier_administratif or [])
            + (resultat.dossier_technique or [])
            + (resultat.offre_financiere or [])
        )
        if toutes:
            resultat.documents_a_fournir = toutes

        pages = extraire_pages(texte)
        src = trouver_source_motif(
            r"dossier\s+administratif|d[ée]claration\s+sur\s+l.honneur|pi[èe]ces\s+(?:justificatives|à\s+fournir)",
            pages,
            flags=re.IGNORECASE,
        )
        if src:
            resultat.sources["documents_a_fournir"] = src
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning("Erreur extraction pieces a fournir: %s", e)
    return resultat

def extraire(texte: str, tentatives: int = 2) -> DonneesExtraites:
    texte = normaliser_texte(texte)
    morceaux = decouper(texte)
    if len(morceaux) > 1:
        morceaux = filtrer_pertinents(morceaux)

    # EXTRACTION 1 : Chiffres clés (budget, caution, délai) — identique à l'original
    resultats, erreurs = [], []
    for morceau in morceaux:
        try:
            resultats.append(extraire_morceau(morceau, tentatives))
        except ValueError as e:
            erreurs.append(str(e))
            continue
        if _suffisant(fusionner(resultats)):
            break

    if morceaux and not resultats:
        raise ValueError(erreurs[0])
    resultat = completer(verifier(fusionner(resultats), texte), texte)
    resultat = enrichir_sources(resultat, texte)

    # EXTRACTION 2 : Clauses administratives et techniques
    resultat = completer_details_complementaires(resultat, texte)

    # EXTRACTION 3 : Pièces à fournir (Dossier administratif, technique, offre financière)
    return extraire_pieces_a_fournir(resultat, texte)


def analyser_dce(db: Session, dce: TenderDocuments) -> TenderDocuments:
    """Extrait les entites d'un TenderDocuments pret (status A_ANALYSER) et enregistre le JSON."""
    try:
        if not dce.contenu_markdown or not dce.contenu_markdown.strip():
            raise ValueError("contenu_markdown vide")
        resultat = extraire(dce.contenu_markdown)
        dce.donnees_extraites = resultat.model_dump(mode="json")
        dce.status = StatutDCE.TERMINE.value
        dce.message_erreur = None
    except Exception as e:
        dce.status = StatutDCE.ERREUR.value
        dce.message_erreur = str(e)[:2000]
    db.commit()
    db.refresh(dce)
    return dce