import streamlit as st
import os
import subprocess
import base64
import requests
import re
import tempfile
import pandas as pd
from pypdf import PdfReader, PasswordType

def get_pdf_info(file_path):
    """Získá informace o PDF verzi a PDF/A shodě pomocí pypdf."""
    try:
        reader = PdfReader(file_path)

        # 1. Získání verze PDF
        pdf_version_str = "N/A"
        if reader.pdf_header:
            match = re.search(r"(\d+\.\d+)", reader.pdf_header)
            if match:
                pdf_version_str = f"PDF {match.group(1)}"
            else:
                pdf_version_str = "PDF (Neznámá verze)"
        else:
            pdf_version_str = "PDF (Chybí hlavička)"

        # 2. Získání PDF/A shody z XMP metadat
        pdfa_status = f"{pdf_version_str} (Není PDF/A)"
        
        # pypdf 3.x+ umožňuje přístup k XMP metadatům přímo
        if reader.xmp_metadata:
            # XMP metadata jsou často XML. Zkusíme je parsovat.
            # Metoda xmp_metadata v pypdf vrací XmpInformation objekt.
            # Pro PDF/A jsou klíčové atributy pdfaid:part a pdfaid:conformance.
            # Tyto jsou často dostupné přes property reader.xmp_metadata.pdfaid_part a reader.xmp_metadata.pdfaid_conformance
            part = getattr(reader.xmp_metadata, 'pdfaid_part', None)
            conformance = getattr(reader.xmp_metadata, 'pdfaid_conformance', None)
            
            if part and conformance:
                pdfa_status = f"PDF/A-{part}{conformance.upper()}"
            elif part: # Někdy je jen part bez conformance
                pdfa_status = f"PDF/A-{part}"

        return pdfa_status
    except Exception as e:
        return f"Chyba při čtení informací: {e}"


def check_pdf_lock(file_path):
    """Kontroluje zámky a oprávnění PDF souboru."""
    try:
        reader = PdfReader(file_path)
        if reader.is_encrypted:
            if reader.decrypt("") == PasswordType.NOT_DECRYPTED:
                return "Heslo (otevření)"
        
        if hasattr(reader, 'user_access_permissions') and reader.user_access_permissions is not None:
            permissions = reader.user_access_permissions
            if not permissions.modify_content and not permissions.fill_form_fields:
                return "Omezeno (úpravy)"

        return "OK"
    except Exception:
        return "Chyba čtení PDF"

def validate_signature(file_content, file_name):
    """Odešle soubor k validaci a vrátí výsledek."""
    url = "https://ec.europa.eu/digital-building-blocks/DSS/webapp-demo/services/rest/validation/validateSignature"
    b64_content = base64.b64encode(file_content).decode("utf-8")
    
    payload = {
        "signedDocument": {
            "bytes": b64_content,
            "name": file_name
        }
    }

    try:
        response = requests.post(url, json=payload, timeout=60)
        response.raise_for_status()  # Vyvolá chybu pro status kódy 4xx/5xx
        data = response.json()
        simple_report = data.get("SimpleReport")
        
        if not simple_report:
            return [{"Stav": "Chyba: Žádný SimpleReport"}]

        signatures = simple_report.get("signatureOrTimestampOrEvidenceRecord") or []
        if not signatures:
            return [{"Stav": "Bez podpisu"}]

        results = []
        for idx, entry in enumerate(signatures, 1):
            sig = entry.get("Signature", {})
            results.append({
                "#": idx,
                "Podepsal": sig.get("SignedBy", "N/A"),
                "Čas podpisu": sig.get("SigningTime", "N/A"),
                "Stav": sig.get("Indication", "N/A"),
                "Úroveň": sig.get("SignatureLevel", {}).get("value", "N/A"),
            })
        return results

    except requests.exceptions.RequestException as e:
        return [{"Stav": f"Chyba sítě: {e}"}]
    except Exception as e:
        return [{"Stav": f"Obecná chyba: {e}"}]

# --- STREAMLIT APLIKACE ---

st.set_page_config(page_title="PDF Signature Validator", layout="wide")
st.title("Validátor PDF Podpisů")
st.markdown("Tato aplikace využívá [DSS validační službu](https://ec.europa.eu/digital-building-blocks/DSS/webapp-demo/doc/dss-documentation.html) Evropské komise.")

# File uploader
uploaded_files = st.file_uploader(
    "Nahrajte jeden nebo více PDF souborů",
    type="pdf",
    accept_multiple_files=True
)

if uploaded_files:
    all_results = []
    
    with st.spinner("Zpracovávám soubory..."):
        for uploaded_file in uploaded_files:
            file_name = uploaded_file.name
            file_content = uploaded_file.getvalue()

            # Pro check_pdf_info a check_pdf_lock potřebujeme dočasný soubor
            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp_file:
                tmp_file.write(file_content)
                temp_file_path = tmp_file.name

            try:
                pdf_info = get_pdf_info(temp_file_path)
                lock_status = check_pdf_lock(temp_file_path)

                base_info = {
                    "Soubor": file_name,
                    "Verze PDF": pdf_info,
                    "Oprávnění": lock_status
                }

                if lock_status not in ["OK", "Omezeno (úpravy)"]:
                    validation_results = [{"Stav": "Validace přeskočena"}]
                else:
                    validation_results = validate_signature(file_content, file_name)

                for res in validation_results:
                    # Spojíme základní informace o souboru s výsledkem validace
                    full_result = {**base_info, **res}
                    all_results.append(full_result)

            finally:
                # Uklidíme dočasný soubor
                os.unlink(temp_file_path)
    
    if all_results:
        st.header("Výsledky Validace")
        
        df = pd.DataFrame(all_results)
        
        # Uspořádání sloupců pro lepší čitelnost
        column_order = [
            "Soubor", "Stav", "#", "Podepsal", "Čas podpisu", 
            "Úroveň", "Verze PDF", "Oprávnění"
        ]
        # Zobrazíme jen sloupce, které skutečně existují v DataFrame
        existing_columns = [col for col in column_order if col in df.columns]
        df = df[existing_columns]

        # Vylepšení zobrazení pro stav
        def style_status(df):
            # Začneme s prázdným DataFrame pro styly
            style = pd.DataFrame('', index=df.index, columns=df.columns)

            # Funkce pro barvení sloupce "Stav"
            def get_status_color(val):
                if val == "TOTAL_PASSED":
                    return 'background-color: #28a745; color: white'
                elif val in ["TOTAL_FAILED", "Chyba sítě"]:
                    return 'background-color: #dc3545; color: white'
                elif val == "INDETERMINATE":
                    return 'background-color: #ffc107; color: black'
                return ''

            # Funkce pro barvení sloupce "Verze PDF"
            def get_pdf_version_color(val):
                if not isinstance(val, str): return ''
                if "PDF/A-3B" in val:
                    return 'background-color: #28a745; color: white'  # Zelená
                elif "PDF/A-3A" in val:
                    return 'background-color: #fd7e14; color: white'  # Oranžová
                elif "PDF/A-" in val:
                    return 'background-color: #ffc107; color: black'  # Žlutá
                elif "(Není PDF/A)" in val or "Chyba" in val:
                    return 'background-color: #dc3545; color: white'  # Červená
                return ''

            # Funkce pro barvení sloupce "Oprávnění"
            def get_permission_color(val):
                if not isinstance(val, str): return ''
                if val == "OK":
                    return 'background-color: #28a745; color: white'  # Zelená
                elif "Omezeno" in val:
                    return 'background-color: #ffc107; color: black'  # Žlutá
                elif "Heslo" in val or "Chyba" in val:
                    return 'background-color: #dc3545; color: white'  # Červená
                return ''

            if 'Stav' in df.columns:
                style['Stav'] = df['Stav'].apply(get_status_color)
            if 'Verze PDF' in df.columns:
                style['Verze PDF'] = df['Verze PDF'].apply(get_pdf_version_color)
            if 'Oprávnění' in df.columns:
                style['Oprávnění'] = df['Oprávnění'].apply(get_permission_color)
            
            return style

        st.dataframe(df.style.apply(style_status, axis=None), use_container_width=True)

else:
    st.info("Nahrajte soubory, které chcete zkontrolovat.")
