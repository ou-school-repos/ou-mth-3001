#!/bin/bash -e

# for debugging
set -x

PROJECT_ROOT="$(git rev-parse --show-toplevel)"
cd "$PROJECT_ROOT"

# User supplied directory path (otherwise default to PROJECT_ROOT)
if [ -z "$1" ]; then
	TARGET_PATH="$PROJECT_ROOT"
else
	TARGET_PATH="$(realpath "$1")"
fi

has_ocrmypdf=0
if command -v ocrmypdf >/dev/null 2>&1; then
	has_ocrmypdf=1
fi

TXT_ROOT="$PROJECT_ROOT/out-txt"
XML_ROOT="$PROJECT_ROOT/out-xml"

process_pdf() {
	pdf="$1"
	fmoddate=$(stat -c "%Y" "$pdf")
	rel_pdf="$(realpath --relative-to="$PROJECT_ROOT" "$pdf" 2>/dev/null || basename "$pdf")"
	rel_stem="${rel_pdf%.pdf}"

	txt_out="$TXT_ROOT/$rel_stem.txt"
	xml_out="$XML_ROOT/$rel_stem.xml"

	mkdir -p "$(dirname "$txt_out")"
	mkdir -p "$(dirname "$xml_out")"

	if [ ! -f "$txt_out" ] || [ "$pdf" -nt "$txt_out" ]; then
		if [ "${PDF_CONVERT_OCR:-0}" = 1 ] && [ "$has_ocrmypdf" -eq 1 ]; then
			tmp_pdf="$(mktemp --suffix=.pdf)"
			ocrmypdf --skip-text --quiet "$pdf" "$tmp_pdf"
			pdftotext -layout "$tmp_pdf" "$txt_out"
			rm -f "$tmp_pdf"
		else
			pdftotext -layout "$pdf" "$txt_out"
		fi
		touch -d "@$fmoddate" "$txt_out"
	fi

	if [ ! -f "$xml_out" ] || [ "$pdf" -nt "$xml_out" ]; then
		pdftohtml -xml -i -nodrm "$pdf" "${xml_out%.xml}" >/dev/null 2>&1 || true
		if [ -f "$xml_out" ]; then
			touch -d "@$fmoddate" "$xml_out"
		fi
	fi
}

if [ -f "$TARGET_PATH" ] && [ "${TARGET_PATH##*.}" = "pdf" ]; then
	process_pdf "$TARGET_PATH"
	exit 0
fi

find "$TARGET_PATH" \
	-type d \( -name out-pdf -o -name out-txt -o -name out-xml -o -name out-djvu -o -name out-png \) -prune -o \
	-type f -name '*.pdf' -print0 |
	while IFS= read -r -d '' pdf; do
		process_pdf "$pdf"
	done
