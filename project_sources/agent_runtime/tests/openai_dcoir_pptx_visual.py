"""Same-engine visual comparison for the synthetic PPTX fixture only."""
import shutil
import subprocess
from pathlib import Path


def render(path, output_dir):
    from openai_dcoir_pptx_roundtrip import digest, require, snapshot

    data, _ = snapshot(path)
    exe = shutil.which('libreoffice') or shutil.which('soffice')
    if exe is None:
        raise RuntimeError('PPTX render qualification unavailable: LibreOffice missing')
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir()
    profile = (output_dir / 'profile').as_uri()
    path = Path(path).resolve()
    result = subprocess.run([exe, '-env:UserInstallation=' + profile, '--headless',
                             '--convert-to', 'pdf:impress_pdf_Export', '--outdir',
                             str(output_dir), str(path)], capture_output=True, text=True,
                            timeout=45, check=False)
    pdf = output_dir / (path.stem + '.pdf')
    require(result.returncode == 0 and pdf.is_file() and pdf.stat().st_size > 0,
            'render failed: ' + (result.stderr + result.stdout)[-500:])
    require(digest(snapshot(path)[0]) == digest(data), 'source changed during rendering')
    return pdf


def visible_content(pdf, tag):
    from openai_dcoir_pptx_roundtrip import FIXED, TITLES, require

    require(len(pdf) == 3, 'visual slide count mismatch')
    expected = ((TITLES[0], FIXED, tag, 'Synthetic training data only.'),
                (TITLES[1], 'Category', 'Count', 'Alpha', 'Beta', 'Synthetic counts'),
                (TITLES[2], 'Synthetic image; no operational evidence.'))
    for i, page in enumerate(pdf):
        text = page.get_text()
        for value in expected[i]:
            require(value in text, f'visual missing content on slide {i+1}: {value}')
    require(pdf[2].get_images(), 'visual picture missing')
    locations = [(i, box) for i, page in enumerate(pdf) for box in page.search_for(tag)]
    require(len(locations) == 1 and locations[0][0] == 0, 'visual marker ambiguous')
    return locations[0][1]


def count_pixels(image):
    from PIL import ImageChops

    red, green, blue = image.split()
    return sum(ImageChops.lighter(ImageChops.lighter(red, green), blue).histogram()[1:])


def compare_renders(before, after):
    """Use a bounded region derived only from the original marker position."""
    import pymupdf
    from PIL import Image, ImageChops, ImageDraw
    from openai_dcoir_pptx_roundtrip import NEW, OLD, require

    scale = 2
    changed, outside = [], []
    with pymupdf.open(before) as a, pymupdf.open(after) as b:
        old_box = visible_content(a, OLD)
        new_box = visible_content(b, NEW)
        region = pymupdf.Rect(old_box.x0 - 4, old_box.y0 - 4,
                              old_box.x0 + 300, old_box.y1 + 4)
        require(region.contains(new_box), 'visual marker escaped allowed edit region')
        for i in range(len(a)):
            require(a[i].rect == b[i].rect, 'visual slide geometry changed')
            pix = [page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False,
                                   colorspace=pymupdf.csRGB) for page in (a[i], b[i])]
            images = [Image.frombytes('RGB', (p.width, p.height), p.samples) for p in pix]
            delta = ImageChops.difference(*images)
            changed.append(count_pixels(delta))
            if i == 0:
                ImageDraw.Draw(delta).rectangle(tuple(round(v * scale) for v in region),
                                                fill=(0, 0, 0))
            outside.append(count_pixels(delta))
        require(changed[0] > 0 and not any(outside),
                f'visual regression: changed={changed}, outside allowed region={outside}')
        return {'slides': len(a), 'changed_pixels': sum(changed), 'per_slide_changed': changed,
                'outside_region_pixels': sum(outside), 'allowed_region_pt': list(region),
                'dpi': scale * 72}
