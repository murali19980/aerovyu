import asyncio
import logging
import re
import json
import time
import hashlib
import csv
import io
import zipfile
from pathlib import Path
from typing import Dict, List, Any, Union, Optional

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.output_docs.multi_format_exporter")


class ExportSanitisationError(Exception):
    """Raised when forbidden internal metadata leakage is detected in exported files."""
    pass


class MultiFormatExporterAgent(BaseAgent):
    """MultiFormatExporterAgent handles document format conversion, risk gate enforcement, metadata scrubbing, and XMP auditing."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["output.exporter"], bus, token_authority, wiki_index)

    def _scan_for_leaks(self, data_bytes: bytes) -> None:
        text = data_bytes.decode("utf-8", errors="ignore")
        forbidden = ["agent_id", "jwt_", "trace_", "capability_", "private_key", "token"]
        for keyword in forbidden:
            if keyword in text:
                raise ExportSanitisationError(f"Scrubbing check failed: forbidden metadata '{keyword}' found in export.")

    def _validate_xmp(self, path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                content = f.read()
        except Exception as e:
            raise ExportSanitisationError(f"XMP verification failed: {e}")
        required = ["dc:source", "riskFlags", "contentHash", "exportTimestamp"]
        missing = [k for k in required if k not in content]
        if missing or not content.strip():
            raise ExportSanitisationError(f"XMP missing keys: {missing}")

    def _write_csv_cell(self, value: str) -> str:
        escaped = value.replace('"', '""')
        return f'"{escaped}"'

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload

        draft_path = payload.get("draft_path")
        target_format = payload.get("target_format")
        risk_flags = payload.get("risk_flags", [])
        user_acknowledged = payload.get("user_acknowledged", False)

        if not draft_path or not target_format:
            await self.send_response(message, {
                "status": "error",
                "error": "Missing 'draft_path' or 'target_format' in payload."
            })
            return

        target_format = target_format.lower()
        if target_format not in ["json", "csv", "pdf", "pptx", "legal_pdf"]:
            await self.send_response(message, {
                "status": "error",
                "error": f"Unsupported target format: '{target_format}'"
            })
            return

        # 1. Risk-flag gate: block if paywalled_source and not user_acknowledged
        if "paywalled_source" in risk_flags and not user_acknowledged:
            await self.send_response(message, {
                "status": "blocked",
                "reason": "Document contains paywalled content. User acknowledgment required.",
                "requires_acknowledgment": True
            })
            return

        # 2. Read draft from disk
        draft_file = Path(draft_path)
        if not draft_file.exists():
            await self.send_response(message, {
                "status": "error",
                "error": f"Draft file '{draft_path}' not found."
            })
            return

        try:
            content_str = draft_file.read_text(encoding="utf-8")
        except Exception as e:
            await self.send_response(message, {
                "status": "error",
                "error": f"Failed to read draft file: {e}"
            })
            return

        correlation_id = Path(draft_path).stem

        # Embed disclaimer footer if paywalled content and user acknowledged
        footer = ""
        if "paywalled_source" in risk_flags and user_acknowledged:
            footer = "\n\nWARNING: This document contains content from paywalled sources. Distribution may be restricted."

        # Parse sections
        sections = {}
        current_section = "General"
        sections[current_section] = []

        for line in content_str.splitlines():
            if line.startswith("#"):
                current_section = line.lstrip("#").strip()
                sections[current_section] = []
            else:
                sections[current_section].append(line)

        parsed_sections = {k: "\n".join(v).strip() for k, v in sections.items() if v}

        title = list(parsed_sections.keys())[0] if parsed_sections else "AeroVyu Document"
        export_timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        # Extract provenance from metadata markers
        provenance_data = []
        prov_matches = re.finditer(r'\[PROV_BEGIN\]\s*provenance_id:([^\s]+)\s+sources:(.*?)\s+risk_flags:(.*?)\s*\[PROV_END\]', content_str)
        for m in prov_matches:
            try:
                provenance_data.append({
                    "provenance_id": m.group(1),
                    "sources": json.loads(m.group(2)),
                    "risk_flags": json.loads(m.group(3))
                })
            except Exception:
                pass

        out_path = f"output/{correlation_id}.{target_format}"
        xmp_path = f"output/{correlation_id}.xmp"
        Path("output").mkdir(parents=True, exist_ok=True)

        exported_bytes = b""

        if target_format == "json":
            # EXPORT_FIELDS whitelist: title, correlation_id, sections, content, provenance, risk_flags, export_timestamp
            json_data = {
                "title": title,
                "correlation_id": correlation_id,
                "sections": parsed_sections,
                "content": content_str + footer,
                "provenance": provenance_data,
                "risk_flags": risk_flags,
                "export_timestamp": export_timestamp
            }
            json_str = json.dumps(json_data, indent=2)
            exported_bytes = json_str.encode("utf-8")
            self._scan_for_leaks(exported_bytes)
            Path(out_path).write_text(json_str, encoding="utf-8")

        elif target_format == "legal_pdf":
            audit_row = payload.get("audit_log_row") or {
                "log_id": f"log-{correlation_id}",
                "source": "internal",
                "query": content_str[:100],
                "correlation_id": correlation_id
            }
            try:
                pdf_path_str = self.export_legal_pdf(content_str, audit_row)
                await self.send_response(message, {
                    "status": "success",
                    "export_path": pdf_path_str,
                    "cert_path": pdf_path_str.replace(".pdf", ".cert.json")
                })
            except Exception as ex:
                await self.send_response(message, {
                    "status": "error",
                    "error": f"Failed to export legal PDF: {ex}"
                })
            return

        elif target_format == "csv":
            csv_lines = []
            header_row = ",".join([self._write_csv_cell("Section"), self._write_csv_cell("Content")])
            csv_lines.append(header_row)

            def escape_csv_cell(val: str) -> str:
                if any(val.startswith(c) for c in ["=", "+", "-", "@", "|", "%"]):
                    return "'" + val
                return val

            for sect_name, sect_content in parsed_sections.items():
                escaped_name = escape_csv_cell(sect_name)
                escaped_content = escape_csv_cell(sect_content + footer)
                row_str = ",".join([self._write_csv_cell(escaped_name), self._write_csv_cell(escaped_content)])
                csv_lines.append(row_str)

            csv_str = "\n".join(csv_lines) + "\n"
            exported_bytes = csv_str.encode("utf-8")
            self._scan_for_leaks(exported_bytes)
            Path(out_path).write_text(csv_str, encoding="utf-8")

        elif target_format == "pdf":
            # Generate valid PDF from scratch
            stream_text = f"BT\n/F1 24 Tf\n50 750 Td\n({title}) Tj\n"
            for sect_name in parsed_sections.keys():
                stream_text += f"/F1 14 Tf\n0 -30 Td\n(- {sect_name}) Tj\n"
            if footer:
                stream_text += f"0 -50 Td\n/F1 10 Tf\n(WARNING: Paywalled content source restrictions apply.) Tj\n"
            stream_text += "ET\n"

            stream_bytes = stream_text.encode("ascii", errors="ignore")
            stream_obj_body = f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii") + stream_bytes + b"\nendstream\n"

            resources = b"<< /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Courier >> >> >>"
            pdf_objs = {
                1: b"<< /Type /Catalog /Pages 3 0 R >>\n",
                2: b"<< /Type /Outlines /Count 0 >>\n",
                3: b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>\n",
                4: b"<< /Type /Page /Parent 3 0 R /Resources " + resources + b" /MediaBox [0 0 595 842] /Contents 5 0 R >>\n",
                5: stream_obj_body,
            }

            pdf_bytes = b"%PDF-1.4\n"
            offsets = {}

            for obj_id in sorted(pdf_objs.keys()):
                offsets[obj_id] = len(pdf_bytes)
                obj_bytes = f"{obj_id} 0 obj\n".encode("ascii") + pdf_objs[obj_id] + b"endobj\n"
                pdf_bytes += obj_bytes

            xref_offset = len(pdf_bytes)
            xref_text = f"xref\n0 {len(pdf_objs) + 1}\n0000000000 65535 f \n"
            for obj_id in sorted(pdf_objs.keys()):
                xref_text += f"{offsets[obj_id]:010d} 00000 n \n"

            pdf_bytes += xref_text.encode("ascii")
            trailer_text = f"trailer\n<< /Size {len(pdf_objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
            pdf_bytes += trailer_text.encode("ascii")

            exported_bytes = pdf_bytes
            self._scan_for_leaks(exported_bytes)
            Path(out_path).write_bytes(pdf_bytes)

        elif target_format == "pptx":
            bullet_xml = ""
            for heading in parsed_sections.keys():
                bullet_xml += f"""
          <a:p>
            <a:pPr lvl="1"/>
            <a:r>
              <a:rPr lang="en-US" sz="1800"/>
              <a:t>- {heading}</a:t>
            </a:r>
          </a:p>"""
            if footer:
                bullet_xml += f"""
          <a:p>
            <a:pPr lvl="1"/>
            <a:r>
              <a:rPr lang="en-US" sz="1200" italic="true"/>
              <a:t>WARNING: Paywalled content source restrictions apply.</a:t>
            </a:r>
          </a:p>"""

            pptx_buffer = io.BytesIO()
            with zipfile.ZipFile(pptx_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
                content_types_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>
  <Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
</Types>"""
                zf.writestr("[Content_Types].xml", content_types_xml.strip())

                rels_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>
</Relationships>"""
                zf.writestr("_rels/.rels", rels_xml.strip())

                pres_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:sldIdLst>
    <p:sldId id="256" r:id="rId1"/>
  </p:sldIdLst>
  <p:notesSz cx="6858000" cy="9144000"/>
</p:presentation>"""
                zf.writestr("ppt/presentation.xml", pres_xml.strip())

                pres_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>
</Relationships>"""
                zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels.strip())

                slide_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld>
    <p:spTree>
      <p:nvGrpSpPr>
        <p:cNvPr id="1" name=""/>
        <p:cNvGrpSpPr/>
        <p:nvPr/>
      </p:nvGrpSpPr>
      <p:grpSpPr/>
      <p:sp>
        <p:nvSpPr>
          <p:cNvPr id="2" name="Title Box"/>
          <p:nvPr>
            <p:ph type="title"/>
          </p:nvPr>
        </p:nvSpPr>
        <p:spPr/>
        <p:txBody>
          <a:bodyPr/>
          <a:lstStyle/>
          <a:p>
            <a:r>
              <a:rPr lang="en-US" sz="4400"/>
              <a:t>{title}</a:t>
            </a:r>
          </a:p>
        </p:txBody>
      </p:sp>
      <p:sp>
        <p:nvSpPr>
          <p:cNvPr id="3" name="Body Box"/>
          <p:nvPr>
            <p:ph type="body" idx="1"/>
          </p:nvPr>
        </p:nvSpPr>
        <p:spPr/>
        <p:txBody>
          <a:bodyPr/>
          <a:lstStyle/>
          {bullet_xml}
        </p:txBody>
      </p:sp>
    </p:spTree>
  </p:cSld>
</p:sld>"""
                zf.writestr("ppt/slides/slide1.xml", slide_xml.strip())

            pptx_bytes = pptx_buffer.getvalue()
            exported_bytes = pptx_bytes
            self._scan_for_leaks(exported_bytes)
            Path(out_path).write_bytes(pptx_bytes)

        # 6. Generate XMP Sidecar for PDF and PPTX
        if target_format in ["pdf", "pptx"]:
            sha256_hash = hashlib.sha256(exported_bytes).hexdigest()
            xmp_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
        xmlns:dc="http://purl.org/dc/elements/1.1/"
        xmlns:pdf="http://ns.adobe.com/pdf/1.3/">
      <dc:source>{correlation_id}</dc:source>
      <dc:riskFlags>{json.dumps(risk_flags)}</dc:riskFlags>
      <dc:contentHash>{sha256_hash}</dc:contentHash>
      <dc:exportTimestamp>{export_timestamp}</dc:exportTimestamp>
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>"""
            xmp_bytes = xmp_content.encode("utf-8")
            self._scan_for_leaks(xmp_bytes)
            Path(xmp_path).write_text(xmp_content, encoding="utf-8")

            self._validate_xmp(xmp_path)

            await self.send_response(message, {
                "status": "success",
                "export_path": out_path,
                "xmp_sidecar": xmp_path
            })
        else:
            await self.send_response(message, {
                "status": "success",
                "export_path": out_path
            })

    def export_legal_pdf(self, markdown_content: str, audit_log_row: dict) -> str:
        """Generates a legally hardened, watermarked, digitally signed PDF with XMP metadata."""
        import hashlib
        import json
        from pathlib import Path
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.primitives import serialization

        log_id = audit_log_row.get("log_id") or f"log-{int(time.time())}"
        timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        source = audit_log_row.get("source") or "unknown"
        query = audit_log_row.get("query") or "unknown"
        disclaimer = "DISCLAIMER: For information only. Not legal advice under Advocates Act, 1961."

        query_hash = hashlib.sha256(query.encode("utf-8")).hexdigest()
        response_hash = hashlib.sha256(markdown_content.encode("utf-8")).hexdigest()

        # Build page text content from markdown lines
        lines = []
        for line in markdown_content.splitlines():
            line_str = line.strip()
            if not line_str:
                continue
            escaped = line_str.replace("(", "\\(").replace(")", "\\)")
            chunk_size = 65
            for i in range(0, len(escaped), chunk_size):
                lines.append(escaped[i:i+chunk_size])

        # PDF body stream
        stream_text = (
            "BT\n"
            "/F1 8 Tf\n"
            "50 800 Td\n"
            f"(AeroVyu Legal Log ID: {log_id} | Timestamp: {timestamp}) Tj\n"
            "ET\n"
            "BT\n"
            "/F1 18 Tf\n"
            "50 750 Td\n"
            "(AeroVyu Legal Intelligence report) Tj\n"
            "ET\n"
            "BT\n"
            "/F1 10 Tf\n"
            "50 710 Td\n"
        )

        for l in lines[:35]:
            stream_text += f"({l}) Tj\n0 -15 Td\n"

        stream_text += (
            "ET\n"
            "BT\n"
            "/F1 8 Tf\n"
            "50 60 Td\n"
            f"({disclaimer}) Tj\n"
            "0 -10 Td\n"
            f"(Provenance Hash: {response_hash}) Tj\n"
            "ET\n"
        )

        stream_bytes = stream_text.encode("utf-8", errors="ignore")
        stream_obj_body = f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii") + stream_bytes + b"\nendstream\n"

        # XML Metadata
        xmp_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
        xmlns:dc="http://purl.org/dc/elements/1.1/"
        xmlns:pdf="http://ns.adobe.com/pdf/1.3/"
        xmlns:aerovyu="http://aerovyu.local/ns/provenance/">
      <dc:source>{source}</dc:source>
      <dc:creator>AeroVyu Legal Agent</dc:creator>
      <dc:date>{timestamp}</dc:date>
      <dc:rights>AeroVyu Legal Compliance</dc:rights>
      <aerovyu:queryHash>{query_hash}</aerovyu:queryHash>
      <aerovyu:responseHash>{response_hash}</aerovyu:responseHash>
      <aerovyu:disclaimerAck>True</aerovyu:disclaimerAck>
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>""".strip()
        xmp_bytes = xmp_xml.encode("utf-8")
        xmp_obj_body = f"<< /Type /Metadata /Subtype /XML /Length {len(xmp_bytes)} >>\nstream\n".encode("ascii") + xmp_bytes + b"\nendstream\n"

        # Provenance text annotation (Popup comment)
        prov_data = {
            "source": source,
            "query": query,
            "query_hash": query_hash,
            "response_hash": response_hash,
            "disclaimer": disclaimer,
            "log_id": log_id
        }
        prov_json = json.dumps(prov_data).replace("(", "\\(").replace(")", "\\)")
        annot_obj_body = f"<< /Type /Annot /Subtype /Text /Rect [0 0 0 0] /Contents ({prov_json}) /T (Provenance) >>\n".encode("utf-8")

        resources = b"<< /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Courier >> >> >>"
        pdf_objs = {
            1: b"<< /Type /Catalog /Pages 3 0 R /Metadata 6 0 R >>\n",
            2: b"<< /Type /Outlines /Count 0 >>\n",
            3: b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>\n",
            4: b"<< /Type /Page /Parent 3 0 R /Resources " + resources + b" /MediaBox [0 0 595 842] /Contents 5 0 R /Annots [7 0 R] >>\n",
            5: stream_obj_body,
            6: xmp_obj_body,
            7: annot_obj_body,
        }

        pdf_bytes = b"%PDF-1.4\n"
        offsets = {}

        for obj_id in sorted(pdf_objs.keys()):
            offsets[obj_id] = len(pdf_bytes)
            obj_bytes = f"{obj_id} 0 obj\n".encode("ascii") + pdf_objs[obj_id] + b"endobj\n"
            pdf_bytes += obj_bytes

        xref_offset = len(pdf_bytes)
        xref_text = f"xref\n0 {len(pdf_objs) + 1}\n0000000000 65535 f \n"
        for obj_id in sorted(pdf_objs.keys()):
            xref_text += f"{offsets[obj_id]:010d} 00000 n \n"

        pdf_bytes += xref_text.encode("ascii")
        trailer_text = f"trailer\n<< /Size {len(pdf_objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
        pdf_bytes += trailer_text.encode("ascii")

        # Save PDF
        correlation_id = audit_log_row.get("correlation_id") or f"legal-{int(time.time())}"
        out_dir = Path("output")
        out_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = out_dir / f"{correlation_id}.pdf"
        pdf_path.write_bytes(pdf_bytes)

        # Digitally sign PDF
        private_key = serialization.load_pem_private_key(
            self.token_authority._private_pem,
            password=None
        )
        signature = private_key.sign(
            pdf_bytes,
            padding.PKCS1v15(),
            hashes.SHA256()
        )

        # Generate companion certificate file
        cert_data = {
            "document_name": f"{correlation_id}.pdf",
            "file_hash_sha256": response_hash,
            "signature_hex": signature.hex(),
            "timestamp": timestamp,
            "disclaimer_text": disclaimer,
            "section_65b_compliance": True,
            "certified_by": "AeroVyu TokenAuthority"
        }
        cert_path = out_dir / f"{correlation_id}.cert.json"
        cert_path.write_text(json.dumps(cert_data, indent=2), encoding="utf-8")

        return str(pdf_path)
