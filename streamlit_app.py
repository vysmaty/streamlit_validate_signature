# /// script
# dependencies = [
#   "requests",
#   "pypdf",
#   "streamlit",
#   "pandas"
# ]
# ///
import base64
import io
import os
import re

import pandas as pd
import requests
import streamlit as st
from pypdf import PasswordType, PdfReader

# --- DSS URL Configuration and Selection ---
PRIMARY_DSS_URL = (
    "https://dss.of.prostorkolem.cz/services/rest/validation/validateSignature"
)
FALLBACK_DSS_URL = "https://ec.europa.eu/digital-building-blocks/DSS/webapp-demo/services/rest/validation/validateSignature"


@st.cache_data(ttl=300)  # Cache for 5 minutes
def get_active_dss_url():
    """Checks for DSS endpoint availability and returns the active URL."""
    st.info(f"Používám validační server Evropské komise: `{FALLBACK_DSS_URL}`")
    try:
        requests.head(FALLBACK_DSS_URL, timeout=5)
        return FALLBACK_DSS_URL
    except requests.exceptions.RequestException:
        st.error("Chyba: Validační server není dostupný. Zkuste to prosím později.")
        return None


# --- PDF Analysis Functions (from pdf_validate_signature.py) ---


def color_status(status):
    """Adds a color tag to status for later styling."""
    if status in ["TOTAL_PASSED", "PASSED"]:
        return f"[green]{status}[/green]"
    elif "FAIL" in status:
        return f"[red]{status}[/red]"
    elif "INDETERMINATE" in status:
        return f"[red]{status}[/red]"  # Treat INDETERMINATE as a failure for clarity
    else:
        return status


def has_signatures(reader):
    """Kontroluje, zda PDF obsahuje elektronické podpisy."""
    try:
        if "/AcroForm" in reader.root_object:
            acroform = reader.root_object["/AcroForm"]
            if hasattr(acroform, "get_object"):
                acroform = acroform.get_object()

            if acroform and "/Fields" in acroform:
                fields = acroform["/Fields"]
                sig_count = 0

                for field_ref in fields:
                    try:
                        field = (
                            field_ref.get_object()
                            if hasattr(field_ref, "get_object")
                            else field_ref
                        )
                        if field.get("/FT") == "/Sig" and "/V" in field:
                            sig_count += 1
                    except Exception:
                        continue
                return (sig_count > 0, sig_count)
        return (False, 0)
    except Exception:
        return (False, 0)


def check_docmdp_restrictions(reader):
    """Kontroluje DocMDP a FieldMDP transformace z certifikačních podpisů."""
    try:
        if "/AcroForm" in reader.root_object:
            acroform = reader.root_object["/AcroForm"]
            if hasattr(acroform, "get_object"):
                acroform = acroform.get_object()

            if acroform and "/Fields" in acroform:
                fields = acroform["/Fields"]
                for field_ref in fields:
                    try:
                        field = (
                            field_ref.get_object()
                            if hasattr(field_ref, "get_object")
                            else field_ref
                        )

                        if field.get("/FT") == "/Sig" and "/V" in field:
                            sig = (
                                field["/V"].get_object()
                                if hasattr(field["/V"], "get_object")
                                else field["/V"]
                            )

                            if "/Reference" in sig:
                                refs = sig["/Reference"]
                                if not isinstance(refs, list):
                                    refs = [refs]

                                for ref_item in refs:
                                    ref = (
                                        ref_item.get_object()
                                        if hasattr(ref_item, "get_object")
                                        else ref_item
                                    )
                                    transform_method = ref.get("/TransformMethod")

                                    if transform_method in ["/DocMDP", "/FieldMDP"]:
                                        if "/TransformParams" in ref:
                                            params = ref["/TransformParams"]
                                            if hasattr(params, "get_object"):
                                                params = params.get_object()
                                            if "/P" in params:
                                                p_value = int(params["/P"])
                                                return (True, p_value, transform_method)
                    except Exception:
                        continue

        if "/Perms" in reader.root_object:
            perms = reader.root_object["/Perms"]
            if hasattr(perms, "get_object"):
                perms = perms.get_object()
            if "/DocMDP" in perms:
                docmdp = perms["/DocMDP"]
                if hasattr(docmdp, "get_object"):
                    docmdp = docmdp.get_object()
                if "/P" in docmdp:
                    p_value = int(docmdp["/P"])
                    return (True, p_value, "/DocMDP")

        return (False, None, None)
    except Exception:
        return (False, None, None)


def check_pdf_lock(reader: PdfReader):
    """Kontroluje zámky a omezení PDF souboru."""
    try:
        if reader.is_encrypted:
            if reader.decrypt("") == PasswordType.NOT_DECRYPTED:
                return "[red]Heslo (otevření)[/red]"

        mdp_found, mdp_p, mdp_type = check_docmdp_restrictions(reader)
        if mdp_found:
            method_name = "FieldMDP" if mdp_type == "/FieldMDP" else "DocMDP"
            if mdp_p == 1:
                return f"[red]Uzamčeno ({method_name} P=1)[/red]"
            elif mdp_p == 2:
                return f"[yellow]Omezeno ({method_name} P=2)[/yellow]"
            elif mdp_p == 3:
                return f"[yellow]Omezeno ({method_name} P=3)[/yellow]"

        has_sig, sig_count = has_signatures(reader)
        if has_sig:
            return "[white]Podepsáno[/white]"

        return "[green]OK[/green]"
    except Exception as e:
        return f"[red]Chyba ({type(e).__name__})[/red]"


def get_pdf_info(reader: PdfReader):
    """Získá informace o PDF verzi a PDF/A shodě."""
    try:
        pdf_version_str = "PDF"
        if reader.pdf_header:
            match = re.search(r"(\d+\.\d+)", reader.pdf_header)
            if match:
                pdf_version_str = f"PDF {match.group(1)}"

        pdfa_text = None
        if reader.xmp_metadata:
            part = getattr(reader.xmp_metadata, "pdfaid_part", None)
            conformance = getattr(reader.xmp_metadata, "pdfaid_conformance", None)
            if part and conformance:
                pdfa_text = f"PDF/A-{part}{conformance.upper()}"
            elif part:
                pdfa_text = f"PDF/A-{part}"

        if not pdfa_text and "/Metadata" in reader.root_object:
            metadata_obj = reader.root_object["/Metadata"]
            if hasattr(metadata_obj, "get_data"):
                try:
                    raw_xmp_data = metadata_obj.get_data().decode(
                        "utf-8", errors="ignore"
                    )
                    part_match = re.search(r"pdfaid:part>(\d+)<", raw_xmp_data)
                    conf_match = re.search(r"pdfaid:conformance>([A-Z])<", raw_xmp_data)
                    if part_match and conf_match:
                        part, conformance = part_match.group(1), conf_match.group(1)
                        pdfa_text = f"PDF/A-{part}{conformance}"
                except Exception:
                    pass

        if pdfa_text:
            if pdfa_text == "PDF/A-3B":
                return f"[green]{pdfa_text}[/green]"
            elif pdfa_text == "PDF/A-3A":
                return f"[orange1]{pdfa_text}[/orange1]"
            elif pdfa_text.startswith("PDF/A-"):
                return f"[yellow]{pdfa_text}[/yellow]"
            else:
                return f"[red]Neznámý PDF/A typ: {pdfa_text}[/red]"
        else:
            return f"[red]{pdf_version_str} (Není PDF/A)[/red]"
    except Exception:
        return "[red]Chyba metadat[/red]"


# --- Main Processing Function ---


def process_single_file(file_content, file_name, active_dss_url):
    """Zpracuje jeden nahraný PDF soubor."""
    results = []
    category = {
        "valid": 0,
        "invalid": 0,
        "unsigned": 0,
        "bad_timestamp": 0,
        "locked": 0,
        "error": 0,
        "not_pdfa": 0,
    }

    try:
        reader = PdfReader(io.BytesIO(file_content))
    except Exception as e:
        error_info = f"[red]Chyba čtení PDF: {type(e).__name__}[/red]"
        results.append(
            {
                "Soubor": file_name,
                "Podpis": error_info,
                "#": "-",
                "Podepsal": "-",
                "Čas": "-",
                "Čas.razítko": "-",
                "Verze PDF": "N/A",
                "Omezení": "N/A",
            }
        )
        category["error"] += 1
        return results, category

    pdf_info = get_pdf_info(reader)
    lock_status = check_pdf_lock(reader)

    if "Není PDF/A" in pdf_info:
        category["not_pdfa"] += 1
    if "Heslo" in lock_status or "Uzamčeno" in lock_status or "Omezeno" in lock_status:
        category["locked"] += 1

    if "Heslo (otevření)" in lock_status:
        results.append(
            {
                "Soubor": file_name,
                "Podpis": "Chráněno heslem",
                "#": "-",
                "Podepsal": "-",
                "Čas": "-",
                "Čas.razítko": "-",
                "Verze PDF": pdf_info,
                "Omezení": lock_status,
            }
        )
        return results, category

    b64_content = base64.b64encode(file_content).decode("utf-8")
    payload = {"signedDocument": {"bytes": b64_content, "name": file_name}}

    try:
        response = requests.post(active_dss_url, json=payload, timeout=30)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        error_desc = f"Chyba validace: {e}"
        results.append(
            {
                "Soubor": file_name,
                "Podpis": error_desc,
                "#": "-",
                "Podepsal": "-",
                "Čas": "-",
                "Čas.razítko": "-",
                "Verze PDF": pdf_info,
                "Omezení": lock_status,
            }
        )
        category["error"] += 1
        return results, category

    data = response.json()
    simple_report = data.get("SimpleReport")
    if not simple_report:
        results.append(
            {
                "Soubor": file_name,
                "Podpis": "Chyba: Žádný SimpleReport",
                "#": "-",
                "Podepsal": "-",
                "Čas": "-",
                "Čas.razítko": "-",
                "Verze PDF": pdf_info,
                "Omezení": lock_status,
            }
        )
        category["error"] += 1
        return results, category

    signatures = simple_report.get("signatureOrTimestampOrEvidenceRecord") or []
    if not signatures:
        results.append(
            {
                "Soubor": file_name,
                "Podpis": "Bez podpisu",
                "#": "-",
                "Podepsal": "-",
                "Čas": "-",
                "Čas.razítko": "-",
                "Verze PDF": pdf_info,
                "Omezení": lock_status,
            }
        )
        category["unsigned"] += 1
        return results, category

    for idx, entry in enumerate(signatures, 1):
        base_info = {
            "Soubor": file_name,
            "#": idx,
            "Verze PDF": pdf_info,
            "Omezení": lock_status,
        }

        if "Signature" in entry:
            sig = entry.get("Signature", {})
            signed_by = sig.get("SignedBy", "Neznámý")
            indication = sig.get("Indication", "???")
            level = sig.get("SignatureLevel", {}).get("value", "N/A")
            signing_time = sig.get("SigningTime", "N/A")

            # Time formatting
            formatted_time = (
                signing_time.replace("T", " ").split(".")[0].split("+")[0]
            )

            colored_indication = color_status(indication)
            if indication in ["TOTAL_PASSED", "PASSED"]:
                category["valid"] += 1
            elif "FAIL" in indication:
                category["invalid"] += 1

            combined_status = (
                f"{colored_indication} ({level})"
                if level != "N/A"
                else colored_indication
            )

            # Timestamp info
            ts_status = "[red]CHYBÍ[/red]"
            has_bad_timestamp = True
            timestamps_data = sig.get("Timestamps", [])
            if timestamps_data:
                ts_info_parts = []
                has_bad_timestamp = False

                timestamps_list = timestamps_data
                if not isinstance(timestamps_data, list):
                    timestamps_list = [timestamps_data]

                if timestamps_list and all(isinstance(i, list) for i in timestamps_list):
                    timestamps_list = [
                        item for sublist in timestamps_list for item in sublist
                    ]

                for timestamp in timestamps_list:
                    ts_object = timestamp
                    if isinstance(timestamp, dict) and "Timestamp" in timestamp:
                        ts_object = timestamp.get("Timestamp")

                    inner_timestamps = ts_object
                    if not isinstance(inner_timestamps, list):
                        inner_timestamps = [inner_timestamps]

                    for ts in inner_timestamps:
                        if isinstance(ts, dict):
                            ts_indication = ts.get("Indication", "???")
                            sub_indication = ts.get("SubIndication", "")
                            colored_ts_indication = color_status(ts_indication)
                            display_text = colored_ts_indication
                            if sub_indication and sub_indication not in ["N/A", ""]:
                                display_text += f" ({sub_indication})"
                            ts_info_parts.append(display_text)

                            if ts_indication not in ["TOTAL_PASSED", "PASSED"]:
                                has_bad_timestamp = True
                        else:
                            ts_info_parts.append(str(ts))
                ts_status = ", ".join(ts_info_parts)

            if has_bad_timestamp:
                category["bad_timestamp"] += 1

            results.append(
                {
                    **base_info,
                    "Podepsal": signed_by,
                    "Čas": formatted_time,
                    "Podpis": combined_status,
                    "Čas.razítko": ts_status,
                }
            )

        elif "Timestamp" in entry:
            ts = entry.get("Timestamp", {})
            ts_time = ts.get("ProductionTime", "N/A")
            ts_indication = color_status(ts.get("Indication", "???"))
            sub_indication = ts.get("SubIndication", "N/A")
            combined_ts = (
                f"{ts_indication} ({sub_indication})"
                if sub_indication != "N/A"
                else ts_indication
            )

            results.append(
                {
                    **base_info,
                    "Podepsal": "Časové razítko",
                    "Čas": ts_time.replace("T", " "),
                    "Podpis": combined_ts,
                    "Čas.razítko": "-",
                }
            )

    return results, category


# --- STREAMLIT UI ---

st.set_page_config(page_title="PDF Signature Validator", layout="wide")
st.title("Pokročilý Validátor PDF Podpisů")
st.markdown(
    """
Tato aplikace detailně analyzuje elektronické podpisy v PDF souborech.
- Využívá [DSS validační službu](https://ec.europa.eu/digital-building-blocks/DSS/webapp-demo/doc/dss-documentation.html) (primárně soukromý server, záložně EU).
- Kontroluje PDF/A shodu.
- Detekuje různé typy zámků a omezení (včetně DocMDP).
- Analyzuje časová razítka u podpisů.
"""
)

# Get active DSS URL and show it
active_dss_url = get_active_dss_url()

uploaded_files = st.file_uploader(
    "Nahrajte jeden nebo více PDF souborů",
    type="pdf",
    accept_multiple_files=True,
    help="Můžete nahrát více souborů najednou.",
)

if uploaded_files and active_dss_url:
    all_results = []
    stats = {
        "valid": 0,
        "invalid": 0,
        "unsigned": 0,
        "bad_timestamp": 0,
        "locked": 0,
        "error": 0,
        "not_pdfa": 0,
        "total_files": len(uploaded_files),
    }

    progress_bar = st.progress(0, "Zpracovávám soubory...")

    for i, uploaded_file in enumerate(uploaded_files):
        file_name = uploaded_file.name
        file_content = uploaded_file.getvalue()

        file_results, file_stats = process_single_file(
            file_content, file_name, active_dss_url
        )
        all_results.extend(file_results)

        for key in stats:
            if key in file_stats:
                stats[key] += file_stats[key]

        progress_bar.progress(
            (i + 1) / len(uploaded_files), f"Zpracovávám: {file_name}"
        )

    if all_results:
        st.header("📊 Statistiky")
        cols = st.columns(4)
        cols[0].metric("✅ Validní podpisy", stats["valid"])
        cols[1].metric("❌ Nevalidní podpisy", stats["invalid"])
        cols[2].metric("⚠️ Bez podpisu", stats["unsigned"])
        cols[3].metric("❌ Nevalidní razítka", stats["bad_timestamp"])
        cols = st.columns(4)
        cols[0].metric("🔒 Uzamčené/Chráněné", stats["locked"])
        cols[1].metric("💥 Chyby zpracování", stats["error"])
        cols[2].metric("📄 Není PDF/A", stats["not_pdfa"])
        cols[3].metric("🗂️ Celkem souborů", stats["total_files"])

        st.header("Výsledky Validace")
        df = pd.DataFrame(all_results)

        column_order = [
            "Soubor",
            "Podpis",
            "#",
            "Podepsal",
            "Čas",
            "Čas.razítko",
            "Verze PDF",
            "Omezení",
        ]
        existing_columns = [col for col in column_order if col in df.columns]
        df = df[existing_columns]

        def style_dataframe(df_to_style):
            """Applies CSS styling to the dataframe based on color tags."""
            styler = pd.DataFrame("", index=df_to_style.index, columns=df_to_style.columns)
            color_map = {
                "green": "background-color: #28a745; color: white;",
                "red": "background-color: #dc3545; color: white;",
                "yellow": "background-color: #ffc107; color: black;",
                "orange1": "background-color: #fd7e14; color: white;",
                "white": "",  # No special style for white
            }

            def apply_color(val):
                if not isinstance(val, str):
                    return ""
                match = re.match(r"\[(green|red|yellow|orange1|white)\]", val)
                if match:
                    return color_map.get(match.group(1), "")
                return ""

            for col in styler.columns:
                if df_to_style[col].dtype == "object":
                    styler[col] = df_to_style[col].apply(apply_color)
            return styler

        def clean_tags(val):
            """Removes color tags for display."""
            if not isinstance(val, str):
                return val
            return re.sub(r"\[(green|red|yellow|orange1|white)\](.*?)(?:\[/\1\])?", r"\2", val)

        df_display = df.map(clean_tags)

        st.dataframe(
            df_display.style.apply(style_dataframe, axis=None), use_container_width=True
        )

elif not active_dss_url:
    st.error("Validace nemůže pokračovat, protože není dostupný žádný validační server.")
else:
    st.info("Nahrajte soubory, které chcete zkontrolovat.")
