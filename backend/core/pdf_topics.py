"""
Utilities to extract topics datasets from PDF files.
Supports:
1. Column-aligned tables extracted via pypdf layout mode (including multi-line cells).
2. Delimiter-separated tables inside PDFs (pipes, tabs, commas, semicolons).
3. Key-value block structures (e.g. Case: H1, Title: ...).
4. Pattern-based lists (e.g. H1: Project Title, Case H1 - Title).
"""
import io
import re
import csv
import logging

try:
    import pypdf
except ImportError:
    pypdf = None

logger = logging.getLogger(__name__)

# Synonyms for table header columns
HEADER_SYNONYMS = {
    'case': 'case_code',
    'case id': 'case_code',
    'case_id': 'case_code',
    'case code': 'case_code',
    'case_code': 'case_code',
    'case no': 'case_code',
    'case_no': 'case_code',
    'code': 'case_code',
    'id': 'case_code',
    's.no': 'case_code',
    'sno': 'case_code',
    'sl.no': 'case_code',
    'sl no': 'case_code',
    'no': 'case_code',
    
    'title': 'title',
    'topic': 'title',
    'topic title': 'title',
    'project title': 'title',
    'project_title': 'title',
    'case title': 'title',
    'case_title': 'title',
    'problem statement': 'title',
    'problem_statement': 'title',
    'project': 'title',
    'project name': 'title',
    'name': 'title',
    
    'domain': 'domain',
    'category': 'domain',
    'field': 'domain',
    'area': 'domain',
    'department': 'domain',
    'dept': 'domain',
    
    'level': 'level',
    'difficulty': 'level',
    'complexity': 'level',
    
    'guide': 'guide',
    'guide name': 'guide',
    'mentor': 'guide',
    'advisor': 'guide',
    'faculty': 'guide',
    'supervisor': 'guide',
    
    'team': 'team',
    'team id': 'team',
    'team_id': 'team',
    'status': 'status',
}

KNOWN_DOMAINS = [
    'Healthcare', 'Climate', 'Agriculture', 'Disaster', 'Education',
    'Finance', 'Cybersecurity and AI Security', 'Cybersecurity', 'AI Security',
    'Manufacturing', 'Mobility', 'AI Reliability', 'Biomedical', 'AgriTech',
    'Quantum AI', 'Energy', 'Robotics', 'Software Engineering', 'IoT'
]

KNOWN_LEVELS = ['High', 'Moderate', 'Low', 'Research', 'Intermediate', 'Beginner', 'Advanced']


def _clean_str(val):
    if val is None:
        return ''
    return str(val).strip()


def extract_pdf_pages_text(stream):
    """
    Extracts text from PDF stream.
    Returns (layout_pages_lines, plain_text)
    """
    if pypdf is None:
        raise ValueError("pypdf is not installed. Please install pypdf to upload PDF files.")
    
    if isinstance(stream, bytes):
        stream = io.BytesIO(stream)
    elif hasattr(stream, 'read'):
        pos = stream.tell() if hasattr(stream, 'tell') else 0
        raw = stream.read()
        if hasattr(stream, 'seek'):
            stream.seek(pos)
        stream = io.BytesIO(raw)

    try:
        reader = pypdf.PdfReader(stream)
    except Exception as e:
        raise ValueError(f"Could not read PDF file: {str(e)}")
    layout_pages_lines = []
    plain_lines = []

    for page in reader.pages:
        # Layout mode preserves column spaces
        try:
            l_text = page.extract_text(extraction_mode="layout") or ""
        except Exception:
            l_text = page.extract_text() or ""
        layout_pages_lines.append(l_text.splitlines())

        p_text = page.extract_text() or ""
        plain_lines.extend(p_text.splitlines())

    return layout_pages_lines, plain_lines


def _match_header_cell(cell):
    cleaned = re.sub(r'[^a-z0-9_\. ]', '', cell.lower().strip())
    return HEADER_SYNONYMS.get(cleaned)


def _parse_pipe_table(lines):
    """Parses markdown/ascii tables like | Case | Title | Domain | Level |"""
    rows = []
    header_indices = {}
    for line in lines:
        line = line.strip()
        if not line or not ('|' in line):
            continue
        # Skip divider lines like |---|---|
        if re.match(r'^[\|\s\-\:\+]+$', line):
            continue
        cells = [c.strip() for c in line.split('|')]
        # Drop leading/trailing empty cells from outer pipes
        if cells and not cells[0]:
            cells = cells[1:]
        if cells and not cells[-1]:
            cells = cells[:-1]
        if not cells:
            continue

        if not header_indices:
            for i, c in enumerate(cells):
                mapped = _match_header_cell(c)
                if mapped:
                    header_indices[mapped] = i
            if 'case_code' in header_indices and 'title' in header_indices:
                continue
            else:
                header_indices = {}
                continue

        # Data row
        case_idx = header_indices.get('case_code')
        title_idx = header_indices.get('title')
        domain_idx = header_indices.get('domain')
        level_idx = header_indices.get('level')
        guide_idx = header_indices.get('guide')

        case_val = cells[case_idx] if case_idx is not None and case_idx < len(cells) else ''
        title_val = cells[title_idx] if title_idx is not None and title_idx < len(cells) else ''

        if case_val and title_val:
            domain_val = cells[domain_idx] if domain_idx is not None and domain_idx < len(cells) else 'Healthcare'
            level_val = cells[level_idx] if level_idx is not None and level_idx < len(cells) else 'Moderate'
            guide_val = cells[guide_idx] if guide_idx is not None and guide_idx < len(cells) else ''
            rows.append({
                'case': case_val,
                'case_code': case_val,
                'title': title_val,
                'domain': domain_val or 'Healthcare',
                'level': level_val or 'Moderate',
                'guide': guide_val
            })
    return rows


def _parse_layout_table(pages_lines):
    """
    Parses column-aligned tables across pages.
    Detects column start offsets from header line and slices lines accordingly.
    Handles wrapped cells across lines.
    """
    all_rows = []

    for lines in pages_lines:
        header_spans = []
        col_names = []
        data_start_idx = -1

        # Look for header line in this page
        for line_idx, line in enumerate(lines):
            line_str = line.strip()
            if not line_str:
                continue
            # Header needs to contain words separated by multiple spaces or tabs
            raw_cols = list(re.finditer(r'\S+(?:\s(?!\s)\S+)*', line))
            matched_cols = []
            for col in raw_cols:
                mapped = _match_header_cell(col.group())
                if mapped:
                    matched_cols.append((mapped, col.start()))

            mapped_names = {m[0] for m in matched_cols}
            if 'case_code' in mapped_names and 'title' in mapped_names:
                # Found header line
                data_start_idx = line_idx + 1
                matched_cols.sort(key=lambda x: x[1])
                spans = []
                for i, (name, start) in enumerate(matched_cols):
                    next_start = matched_cols[i + 1][1] if i + 1 < len(matched_cols) else None
                    spans.append((name, start, next_start))
                header_spans = spans
                break

        if not header_spans or data_start_idx == -1:
            continue

        page_records = []
        pending_prefix = ''

        for line in lines[data_start_idx:]:
            if not line.strip():
                continue
            # Skip separator lines
            if re.match(r'^[=\-\_\s\+]+$', line.strip()):
                continue
            # Skip if this line is a repeated header
            raw_tokens = [t.group().lower() for t in re.finditer(r'\S+', line)]
            if any(t in ('case', 'code') for t in raw_tokens) and any(t in ('title', 'topic') for t in raw_tokens):
                continue

            extracted = {}
            for name, start, end in header_spans:
                cell_text = line[start:end].strip() if end is not None else line[start:].strip()
                extracted[name] = cell_text

            case_val = extracted.get('case_code', '')
            title_val = extracted.get('title', '')
            domain_val = extracted.get('domain', '')
            level_val = extracted.get('level', '')
            guide_val = extracted.get('guide', '')

            if case_val:
                # New row started
                full_title = (pending_prefix + ' ' + title_val).strip() if pending_prefix else title_val
                pending_prefix = ''
                page_records.append({
                    'case': case_val,
                    'case_code': case_val,
                    'title': full_title,
                    'domain': domain_val or 'Healthcare',
                    'level': level_val or 'Moderate',
                    'guide': guide_val
                })
            else:
                # Continuation of previous row's title or multi-line cell
                if title_val:
                    if page_records:
                        page_records[-1]['title'] = (page_records[-1]['title'] + ' ' + title_val).strip()
                    else:
                        pending_prefix = (pending_prefix + ' ' + title_val).strip()
                if guide_val and page_records and not page_records[-1]['guide']:
                    page_records[-1]['guide'] = guide_val
                if domain_val and page_records and page_records[-1]['domain'] == 'Healthcare':
                    page_records[-1]['domain'] = domain_val
                if level_val and page_records and page_records[-1]['level'] == 'Moderate':
                    page_records[-1]['level'] = level_val

        all_rows.extend(page_records)

    return all_rows


def _parse_csv_text(text):
    """Parses CSV/TSV formatted lines in PDF."""
    try:
        sample = text[:2048]
        sniffer = csv.Sniffer()
        dialect = sniffer.sniff(sample, delimiters=',;\t')
        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        parsed = []
        for row in reader:
            item = {}
            for k, v in row.items():
                mapped = _match_header_cell(str(k or ''))
                if mapped:
                    item[mapped] = str(v or '').strip()
            if item.get('case_code') and item.get('title'):
                item['case'] = item['case_code']
                item.setdefault('domain', 'Healthcare')
                item.setdefault('level', 'Moderate')
                item.setdefault('guide', '')
                parsed.append(item)
        return parsed
    except Exception:
        return []


def _parse_key_value(lines):
    """Parses blocks like Case: H1, Title: ..."""
    rows = []
    current = {}
    for line in lines:
        line = line.strip()
        if not line:
            if current.get('case_code') and current.get('title'):
                current['case'] = current['case_code']
                current.setdefault('domain', 'Healthcare')
                current.setdefault('level', 'Moderate')
                current.setdefault('guide', '')
                rows.append(current)
                current = {}
            continue

        m = re.match(r'^([a-zA-Z\s_\.]+)\s*[:=]\s*(.+)$', line)
        if m:
            key, val = m.group(1).strip().lower(), m.group(2).strip()
            mapped = _match_header_cell(key)
            if mapped:
                if mapped == 'case_code' and current.get('case_code'):
                    # Save preceding completed item
                    if current.get('title'):
                        current['case'] = current['case_code']
                        current.setdefault('domain', 'Healthcare')
                        current.setdefault('level', 'Moderate')
                        current.setdefault('guide', '')
                        rows.append(current)
                    current = {}
                current[mapped] = val
        else:
            # Maybe title continuation
            if 'title' in current and not current.get('domain'):
                current['title'] = (current['title'] + ' ' + line).strip()

    if current.get('case_code') and current.get('title'):
        current['case'] = current['case_code']
        current.setdefault('domain', 'Healthcare')
        current.setdefault('level', 'Moderate')
        current.setdefault('guide', '')
        rows.append(current)

    return rows


def _parse_pattern_lines(lines):
    """
    Parses lines with codes like:
    H1: AI-Based Brain Aneurysm Triage
    H2 - Digitisation of Paper ECGs
    1. Automatic Bug Finding
    [H1] Title
    """
    rows = []
    line_pattern = re.compile(
        r'^(?:Case|Topic|Project)?\s*[\[\(]?([A-Za-z]{1,5}\d{1,5}|\d{1,5}|[A-Za-z0-9_-]{2,12})[\]\)]?[\s\.\:\-\–\—\t]+(.+)$',
        re.IGNORECASE
    )

    for line in lines:
        line = line.strip()
        if not line:
            continue
        m = line_pattern.match(line)
        if not m:
            continue
        case_code = m.group(1).strip()
        rest = m.group(2).strip()

        # Try to extract Domain or Level from rest if present in brackets or trailing
        domain = 'Healthcare'
        level = 'Moderate'
        guide = ''

        # Check for trailing (Healthcare, High) or similar metadata
        meta_m = re.search(r'[\(\[\{]([^\)\]\}]+)[\)\]\}]\s*$', rest)
        if meta_m:
            meta_str = meta_m.group(1)
            parts = [p.strip() for p in re.split(r'[,;/|]', meta_str)]
            matched_any = False
            for part in parts:
                for kd in KNOWN_DOMAINS:
                    if part.lower() == kd.lower():
                        domain = kd
                        matched_any = True
                        break
                for kl in KNOWN_LEVELS:
                    if part.lower() == kl.lower():
                        level = kl
                        matched_any = True
                        break
            if matched_any:
                rest = rest[:meta_m.start()].strip()

        # Clean trailing punctuation from title
        title = rest.rstrip(' ,;-')
        if case_code and title and len(title) > 3:
            rows.append({
                'case': case_code,
                'case_code': case_code,
                'title': title,
                'domain': domain,
                'level': level,
                'guide': guide
            })
    return rows


def parse_topics_from_pdf(stream_or_bytes):
    """
    Main entry point: parses topic rows from a PDF file stream or bytes.
    Tries strategies in order of specificity:
    1. Layout table (column-aligned table).
    2. Pipe table (| Case | Title | ...).
    3. CSV/TSV table inside PDF text.
    4. Key-Value pairs (Case: ..., Title: ...).
    5. Pattern lines (H1: Title, etc.).
    """
    layout_pages_lines, plain_lines = extract_pdf_pages_text(stream_or_bytes)
    all_layout_lines = [l for page in layout_pages_lines for l in page]

    # Strategy 1: Layout table (column detection)
    rows = _parse_layout_table(layout_pages_lines)
    if rows:
        return rows

    # Strategy 2: Pipe-delimited table
    rows = _parse_pipe_table(all_layout_lines or plain_lines)
    if rows:
        return rows

    # Strategy 3: CSV/TSV
    full_plain_text = '\n'.join(plain_lines)
    rows = _parse_csv_text(full_plain_text)
    if rows:
        return rows

    # Strategy 4: Key-Value blocks
    rows = _parse_key_value(plain_lines)
    if rows:
        return rows

    # Strategy 5: Pattern-based line matching
    rows = _parse_pattern_lines(plain_lines)
    if rows:
        return rows

    return []
