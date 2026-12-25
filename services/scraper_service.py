import os
import time
from datetime import datetime
from playwright.sync_api import TimeoutError
from config import settings


def parser_date_limite(texte):
    if not texte:
        return None
    try:
        return datetime.strptime(texte.strip(), "%d/%m/%y %H:%M")
    except ValueError:
        return None


def nettoyer_montant(texte):
    if not texte:
        return 0.0
    propre = texte.replace("DH", "").replace(" ", "").replace("\xa0", "").replace(",", ".").strip()
    try:
        return float(propre)
    except ValueError:
        return 0.0

def recuperer_urls_offres(page, limite=5):
    print(f"🔍 Scan de la page des marchés : {settings.URL_RECHERCHE}")
    page.goto(settings.URL_RECHERCHE)
    page.wait_for_timeout(4000)

    liens_locator = page.locator("a[href*='/marches/']")
    urls_trouvees = []

    for i in range(liens_locator.count()):
        href = liens_locator.nth(i).get_attribute("href")
        if href and "https://marchefacile.ma/marches/" in href and href not in urls_trouvees:
            urls_trouvees.append(href)

    print(f"✅ {len(urls_trouvees)} offres détectées.")
    return urls_trouvees[:limite]


def extraire_metadata_offre(page):
    print("🔍 Extraction des métadonnées en cours...")
    try:
        reference_id = page.locator("xpath=//*[normalize-space() ='Référence']/following-sibling::*[1]").first.text_content()
        estimation_texte = page.locator("xpath=//*[normalize-space() ='Estimation']/following-sibling::*[1]").first.text_content()
        caution_texte = page.locator("xpath=//*[normalize-space() ='Caution provisoire']/following-sibling::*[1]").first.text_content()
        title = page.locator("#market-title").text_content()
        lieu_texte = page.locator("xpath=//*[normalize-space()=\"Lieu d'exécution\"]/following-sibling::*[1]").first.text_content()
        date_limite = page.locator("xpath=//*[normalize-space()='Date limite']/following-sibling::*[1]").first.text_content()
        categories_elements = page.locator(".flex.flex-wrap.gap-2 > *").all_text_contents()

        return {
            "reference_id": reference_id.strip(),
            "title": title.strip() if title else "offre_sans_nom",
            "lieu_execution": lieu_texte.strip().upper() if lieu_texte else "",
            "date_limite": parser_date_limite(date_limite),
            "estimation_mad": nettoyer_montant(estimation_texte),
            "caution_mad": nettoyer_montant(caution_texte),
            "sous_categories": [cat.strip() for cat in categories_elements if cat.strip()],
        }
    except Exception as e:
        print(f"❌ Impossible d'extraire les métadonnées : {e}")
        return {
            "reference_id": f"ERREUR-{int(time.time())}",
            "title": "offre_en_erreur",
            "lieu_execution": "",
            "estimation_mad": 0.0,
            "date_limite": None,
            "caution_mad": 0.0,
            "sous_categories": [],
        }


def telecharger_dce_portail_officiel(page, reference_id: str):
    """
    Clique sur le lien vers le portail officiel, remplit le formulaire et télécharge le ZIP.
    Retourne (chemin_final, nom_fichier) en cas de succès, ou None en cas d'échec.
    """
    lien_portail = page.locator("a:has-text('Voir sur le portail officiel')")
    if not lien_portail.is_visible():
        print("⚠️ Bouton 'Voir sur le portail officiel' invisible.")
        return None

    url_officielle = lien_portail.get_attribute("href")
    print(f"🔗 Redirection directe vers : {url_officielle}")

    page.wait_for_timeout(1500)
    page.goto(url_officielle)
    page.wait_for_load_state("domcontentloaded")

    bouton_dossier = page.locator("a[href*='EntrepriseDemandeTelechargementDce']")
    try:
        bouton_dossier.wait_for(state="visible", timeout=15000)
    except TimeoutError:
        chemin_photo = os.path.join(settings.DOSSIER_TELECHARGEMENT, f"debug_{reference_id}.png")
        page.screenshot(path=chemin_photo, full_page=True)
        print(f"⚠️ Lien DCE introuvable. Capture sauvegardée : {chemin_photo}")
        return None

    bouton_dossier.click()
    page.wait_for_load_state("domcontentloaded")

    print("📝 Remplissage du formulaire du portail officiel...")
    page.locator("#ctl0_CONTENU_PAGE_EntrepriseFormulaireDemande_nom").fill("Moulim")
    page.locator("#ctl0_CONTENU_PAGE_EntrepriseFormulaireDemande_prenom").fill("Anass")
    page.locator("#ctl0_CONTENU_PAGE_EntrepriseFormulaireDemande_email").fill("anass.it.moulim@gmail.com")
    page.locator("#ctl0_CONTENU_PAGE_EntrepriseFormulaireDemande_raisonSocial").fill("Projet Universitaire")
    page.locator("#ctl0_CONTENU_PAGE_EntrepriseFormulaireDemande_accepterConditions").check()
    page.locator("#ctl0_CONTENU_PAGE_validateButton").click()
    page.wait_for_load_state("domcontentloaded")

    bouton_telecharger = page.locator("#ctl0_CONTENU_PAGE_EntrepriseDownloadDce_completeDownload")
    with page.expect_download(timeout=120000) as download_info:
        bouton_telecharger.click()

    download = download_info.value
    chemin_final = os.path.join(settings.DOSSIER_TELECHARGEMENT, download.suggested_filename)
    download.save_as(chemin_final)
    return chemin_final, download.suggested_filename
