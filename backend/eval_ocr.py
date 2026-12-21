"""Compare raw and cleaned Gemini OCR without Django. Rates are fractions, not percentages."""
import argparse
import csv
from pathlib import Path
from statistics import mean, median
from tempfile import TemporaryDirectory
from time import perf_counter

from apps.core.cleaning_service import clean_board_image


def distance(a, b):
    """Levenshtein distance over characters or word tokens, using two rows."""
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            row.append(min(previous[j] + 1, row[-1] + 1, previous[j - 1] + (x != y)))
        previous = row
    return previous[-1]


def evaluate(image, cleaned, ocr):
    truth = image.with_suffix('.txt')
    reference = truth.read_text(encoding='utf-8-sig').strip() if truth.is_file() else None
    row = {'image': image.name, 'ground_truth': 'missing' if reference is None else
           ('paired' if reference else 'empty'), 'status': 'ok' if ocr else 'dry-run'}
    start = perf_counter()
    clean_board_image(str(image), str(cleaned), strength=0.5)
    row['preprocess_ms'] = (perf_counter() - start) * 1000
    if ocr:
        for label, path in [('raw', image), ('cleaned', cleaned)]:
            start = perf_counter()
            result = ocr(str(path))
            row[label + '_ms'] = (perf_counter() - start) * 1000
            if reference:
                text = result['text'].strip()
                words = reference.split()
                row[label + '_cer'] = distance(reference, text) / len(reference)
                row[label + '_wer'] = distance(words, text.split()) / len(words)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--dry-run', action='store_true', help='Skip Gemini; still export preprocessing times')
    parser.add_argument('--output', type=Path, default=Path('ocr_eval_results.csv'))
    args = parser.parse_args()
    if not args.folder.is_dir() or args.output.suffix.lower() != '.csv' or args.output.is_symlink():
        parser.error('Provide an image folder and a regular .csv output path')
    images = sorted(p for p in args.folder.iterdir() if p.is_file() and p.suffix.lower() in {'.jpg', '.jpeg', '.png'})
    if not images:
        parser.error('No JPEG or PNG images found')

    ocr = None
    if not args.dry_run:
        from apps.core.ocr_service import run_gemini_ocr  # Loads backend/.env
        ocr = run_gemini_ocr

    metrics = ['preprocess_ms', 'raw_ms', 'cleaned_ms', 'raw_cer', 'cleaned_cer', 'raw_wer', 'cleaned_wer']
    rows = []
    with TemporaryDirectory() as tmp:
        for i, image in enumerate(images):
            try:
                rows.append(evaluate(image, Path(tmp) / f'{i}.png', ocr))
            except Exception as exc:
                # Exclude incomplete comparisons from both arms; never export API error bodies.
                rows.append({'image': image.name, 'status': 'error:' + type(exc).__name__})

    failed = sum(row['status'].startswith('error:') for row in rows)
    print(f'Images: {len(images)}, errors: {failed}, CSV: {args.output}')
    for state in ('paired', 'missing', 'empty'):
        print(f'{state}: {sum(row.get("ground_truth") == state for row in rows)}')
    with args.output.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=['image', 'ground_truth', 'status', *metrics])
        writer.writeheader()
        writer.writerows(rows)
        for aggregate in (mean, median):
            summary = {'status': aggregate.__name__}
            for key in metrics:
                values = [row[key] for row in rows if key in row]
                if values:
                    summary[key] = aggregate(values)
            writer.writerow(summary)
            print(aggregate.__name__, ' '.join(f'{k}={summary[k]:.4f}' for k in metrics if k in summary))
    return int(bool(failed))


if __name__ == '__main__':
    raise SystemExit(main())
