from sqlalchemy import select
from models.tender import StatutDCE
from services.extraction_service import analyser_dce
import os
from celery import Celery
from playwright.sync_api import sync_playwright
from config import settings
from database import SessionLocal
from models import Company, Tender, TenderDocuments
from services.scraper_service import (
    recuperer_urls_offres,
    extraire_metadata_offre,
    telecharger_dce_portail_officiel,
)
from services.matching_service import matcher_offre
from services.notifications import envoyer_alerte_email
from services.storage_service import uploader_dce_vers_minio
from datetime import datetime, timezone
from services.tender_service import (
    necessite_matching_global,
    marquer_matching_global
)

celery_app = Celery(
    "worker",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
)


# # Celery Beat : intervalle configurable (en secondes).
# intervalle_veille = float(os.getenv("VEILLE_INTERVAL_SECONDS", "900"))
# if intervalle_veille <= 0:
#     raise ValueError("VEILLE_INTERVAL_SECONDS doit être positif")

# celery_app.conf.timezone = "Africa/Casablanca"
# celery_app.conf.beat_schedule = {
#     "veille-automatique-marches-publics": {
#         "task": "services.celery_worker.tache_veille_automatique",
#         "schedule": intervalle_veille,
#         "options": {"expires": intervalle_veille},
#     },
# }


@celery_app.task
def tache_scraping_asynchrone(id_profil: str):
    return executer_scraping(id_profil=id_profil)


@celery_app.task(name="services.celery_worker.tache_veille_automatique")
def tache_veille_automatique():
    return executer_scraping(automatique=True)


def executer_scraping(id_profil=None, automatique=False):
    db = SessionLocal()
    try:
        if automatique:
            profils_clients = db.query(Company).all()
        else:
            if id_profil is None:
                raise ValueError("Identifiant du profil obligatoire")
            profils_clients = (
                db.query(Company)
                .filter(Company.id_profil == id_profil)
                .all()
            )

        mode = "AUTOMATIQUE" if automatique else "MANUEL"
        print(f"Mode de scraping : {mode}")
        if not profils_clients:
            print("Aucun profil client en base. Fin de tâche.")
            return

        print(f"{len(profils_clients)} profils chargés depuis DB.")

        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled"],
            )
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                viewport={"width": 1920, "height": 1080},
                locale="fr-FR",
                timezone_id="Africa/Casablanca",
                extra_http_headers={"Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7"},
            )
            context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            page = context.new_page()

            print("🔐 Authentification...")
            page.goto(settings.URL_LOGIN)
            page.fill("input[id='email']", settings.MARCHEFACILE_EMAIL)
            page.fill("input[id='password']", settings.MARCHEFACILE_PASSWORD)
            page.locator("#contenu").get_by_role("button", name="Se connecter").click()
            page.wait_for_timeout(3000)

            urls_offres = recuperer_urls_offres(page, limite=1)
            if not urls_offres:
                print("⚠️ Aucune offre trouvée à scraper.")
                browser.close()
                return

            for index, url_offre in enumerate(urls_offres):
                print(f"\n[{index + 1}/{len(urls_offres)}] 🌐 Navigation vers : {url_offre}")
                try:
                    page.goto(url_offre)
                    page.wait_for_timeout(3000)

                    offre_extraite = extraire_metadata_offre(page)
                    if automatique and not necessite_matching_global(
                        db, offre_extraite["reference_id"]
                    ):
                        print("⏭️ Offre déjà traitée globalement.")
                        continue

                    nouvelle_offre = Tender(
                        reference_id=offre_extraite["reference_id"],
                        titre=offre_extraite["title"],
                        url_source=url_offre,
                        date_limite=offre_extraite["date_limite"],
                        lieu_execution=offre_extraite["lieu_execution"],
                        estimation_mad=offre_extraite["estimation_mad"],
                        caution_mad=offre_extraite["caution_mad"],
                        sous_categories=offre_extraite["sous_categories"],
                    )
                    nouvelle_offre = db.merge(nouvelle_offre)
                    db.commit()

                    telechargement_requis, alertes_a_notifier = matcher_offre(
                        db,
                        nouvelle_offre,
                        profils_clients
                    )

                    if not telechargement_requis:
                        if automatique:
                            marquer_matching_global(nouvelle_offre)
                        db.commit()
                        print(
                            f"⏭️ Offre {nouvelle_offre.reference_id} "
                            "enregistrée, mais aucun profil compatible."
                        )
                        continue

                    dce_existant = db.query(TenderDocuments).filter(
                        TenderDocuments.reference_offre == nouvelle_offre.reference_id
                    ).first()

                    if not dce_existant:
                        resultat_dce = telecharger_dce_portail_officiel(
                            page, nouvelle_offre.reference_id
                        )
                        if not resultat_dce:
                            print("⚠️ Échec du téléchargement DCE.")
                            db.rollback()
                            continue

                        chemin_temporaire, nom_fichier = resultat_dce
                        chemin_minio = uploader_dce_vers_minio(
                            chemin_temporaire, nom_fichier
                        )
                        if not chemin_minio:
                            raise RuntimeError("Échec du stockage DCE dans MinIO")

                        db.add(TenderDocuments(
                            reference_offre=nouvelle_offre.reference_id,
                            chemin_local_zip=chemin_minio,
                            nom_fichier=nom_fichier,
                        ))
                    else:
                        print("📁 DCE déjà disponible.")

                    if automatique:
                        marquer_matching_global(nouvelle_offre)
                    db.commit()

                    # Les alertes sont persistées avant tout envoi SMTP.
                    for item in alertes_a_notifier:
                        if item["alerte"].email_envoye:
                            continue
                        try:
                            envoye = envoyer_alerte_email(
                                destinataire=item["email"],
                                offre_titre=item["titre"],
                                reference_id=item["reference_id"],
                                url_source=item["url_source"],
                            )
                            if envoye:
                                item["alerte"].email_envoye = True
                                item["alerte"].date_envoi_email = datetime.now(timezone.utc)
                                print(f"   📧 Email envoyé à {item['email']} pour {item['reference_id']}")
                            else:
                                print(f"   ⚠️ Email non envoyé pour {item['reference_id']}")
                        except Exception as e:
                            print(f"   ⚠️ Échec envoi email à {item['email']} : {e}")

                    db.commit()

                    # --- AJOUTER CES 3 LIGNES ICI ---
                    if not dce_existant:
                        print("🛑 1 seul DCE téléchargé, arrêt du scraping de test.")
                        break
                    # -------------------------------

                except Exception as e:
                    db.rollback()
                    print(f"❌ Erreur sur {url_offre} : {e}")

            browser.close()
            print("\n✅ Extraction terminée.")
    except Exception as e:
        db.rollback()
        print(f"❌ Erreur globale Celery : {e}")
        raise
    finally:
        db.close()
        
@celery_app.task(
    time_limit=3 * 3600,
    soft_time_limit=3 * 3600 - 60
)
def tache_parsing_asynchrone(id_profil: str):

    from services.parser_service import traiter_en_attente

    return traiter_en_attente(id_profil=id_profil)


@celery_app.task
def tache_analyser_dce(reference_offre: str) -> str:
    """Tache Celery (Binome 3) : analyse un DCE precis identifie par reference_offre."""
    db = SessionLocal()
    try:
        dce = db.scalars(
            select(TenderDocuments)
            .where(TenderDocuments.reference_offre == reference_offre)
            .with_for_update(skip_locked=True)
            .limit(1)
        ).first()
        if dce is None:
            return f"DCE introuvable ou verrouille pour {reference_offre}"
        if dce.status == StatutDCE.A_PARSER.value:
            return f"DCE {reference_offre} encore en statut A_PARSER"
        analyser_dce(db, dce)
        return f"DCE {reference_offre} -> {dce.status}"
    finally:
        db.close()


@celery_app.task
def tache_analyser_dce_en_attente() -> int:
    """Tache Celery (Binome 3) : traite tous les DCE ayant le statut A_ANALYSER."""
    traites = 0
    while True:
        db = SessionLocal()
        try:
            dce = db.scalars(
                select(TenderDocuments)
                .where(TenderDocuments.status == StatutDCE.A_ANALYSER.value)
                .order_by(TenderDocuments.date_telechargement)
                .with_for_update(skip_locked=True)
                .limit(1)
            ).first()
            if dce is None:
                break
            analyser_dce(db, dce)
            traites += 1
        finally:
            db.close()
    return traites
