"""Read material semantics and resolve maps within one UmaViewer texture family."""
import re
from pathlib import Path
from unicodedata import normalize

import bpy

FACIAL = {'eye', 'eye_highlight', 'eyebrow', 'eyelash', 'mouth', 'cheek'}
PARTS = (
    ('cheek', ('cheek', 'blush', 'hoho')),
    ('mouth', ('mouth', 'teeth', 'tongue', 'lip_')),
    ('eyebrow', ('eyebrow', 'eye_brow', 'brow', 'mayu')),
    ('eyelash', ('eyelash', 'eye_lash', 'lash', 'matuge', 'matsuge')),
    ('eye_highlight', ('eyehi', 'eye_hi', 'eye_highlight', 'eyehighlight')),
    ('eye', ('eye', 'iris', 'pupil')),
    ('ear', ('_ear', 'mimi')),
    ('tail', ('tail',)),
    ('hair', ('hair', 'bangs')),
    ('face', ('face', 'headskin')),
    ('accessory', ('accessory', 'accessories', '_acc', 'ribbon', 'hat_', 'jewel')),
    ('clothing', ('cloth', 'dress', 'skirt', 'sleeve', 'shoe', 'boot', 'outfit')),
    ('body', ('bdy', 'body', 'skin')),
)
EXTENSIONS = {'.png', '.tga', '.jpg', '.jpeg', '.bmp', '.exr', '.tif', '.tiff', '.webp'}
DATA_MAP = re.compile(r'_(ctrl|control|base|shad_c|shadow|emi|emission|mask|alpha|area|eyehi\d+)$')
DIFFUSE = re.compile(r'_(diff|diffuse|albedo|color)$')


def clean(text):
    return re.sub(r'\.\d{3,}$', '', normalize('NFC', text).casefold())


def stem(text):
    name = clean(text.replace('\\', '/').rsplit('/', 1)[-1])
    return clean(Path(name).stem if Path(name).suffix in EXTENSIONS else name)


def path_of(image):
    if not image.filepath:
        return None
    return Path(bpy.path.abspath(image.filepath, library=image.library)).resolve()


def classify(material, image):
    mmd = getattr(material, 'mmd_material', None)
    names = [material.name, getattr(mmd, 'name_j', ''), getattr(mmd, 'name_e', '')]
    if image:
        names.extend((image.name, image.filepath))
    # A cheek or an eyebrow can be stored in a texture named face0.
    tokens = ['_' + stem(s) + '_' for s in names if s]
    for part, keywords in PARTS:
        if any(word in token for token in tokens for word in keywords):
            return part
    return None


def upstream(socket):
    """Travel only active connections, retaining vector mapping and Mix nodes."""
    visited = set()
    queue = [l.from_node for l in socket.links]
    while queue:
        node = queue.pop(0)
        if node in visited:
            continue
        visited.add(node)
        yield node
        if node.type != 'TEX_IMAGE':
            queue.extend(l.from_node for s in node.inputs if s.enabled for l in s.links)


def diffuse_node(material):
    tree = material.node_tree
    if not tree:
        return None
    surface = next((n.inputs['Surface'] for n in tree.nodes
                    if n.type == 'OUTPUT_MATERIAL' and n.is_active_output), None)
    active = list(upstream(surface)) if surface else []
    preferred = {n for node in active for socket in node.inputs
                 if socket.name.strip().casefold() in ('base tex', 'base color', 'diffuse texture', 'albedo')
                 for n in upstream(socket)}
    scored = []
    for node in tree.nodes:
        if node.type != 'TEX_IMAGE' or not node.image:
            continue
        name = stem(node.image.filepath or node.image.name)
        if DATA_MAP.search(name) and node not in preferred:
            continue
        score = (100 * (node in preferred) + 40 * (node in active) +
                 15 * bool(DIFFUSE.search(name) or re.search('_eye0$', name)) +
                 5 * (node.name == 'mmd_base_tex'))
        scored.append((score, node))
    return max(scored, key=lambda item: item[0])[1] if scored else None


def siblings(folder):
    if not folder.is_dir():
        return []
    paths = [p for p in folder.iterdir() if p.suffix.casefold() in EXTENSIONS and p.is_file()]
    if clean(folder.name) != 'texture2d':
        for d in folder.iterdir():
            if d.is_dir() and clean(d.name) == 'texture2d':
                paths.extend(siblings(d))
    return paths


class Textures:
    def __init__(self):
        self.existing = set(bpy.data.images)
        self.folders = {}
        self.copies = {}
        self.loaded = {}
        self.missing = []
        self.assigned = []

    def files(self, directory):
        if directory not in self.folders:
            self.folders[directory] = siblings(directory)
        return self.folders[directory]

    def load(self, path):
        if path not in self.loaded:
            self.loaded[path] = bpy.data.images.load(str(path), check_existing=True)
        return self.loaded[path]

    def color(self, image, space):
        # Never change the interpretation of an image used by an existing material.
        if image.colorspace_settings.name == space:
            return image
        if image not in self.existing and not image.users:
            image.colorspace_settings.name = space
            return image
        key = (image, space)
        if key not in self.copies:
            copy = image.copy()
            copy.colorspace_settings.name = space
            self.copies[key] = copy
        return self.copies[key]

    def source(self, image):
        if image.packed_file or image.source != 'FILE' or image.is_dirty:
            return image
        path = path_of(image)
        if path and path.is_file():
            return image
        if path:
            options = [f for f in self.files(path.parent) if clean(f.name) == clean(path.name)]
            if len(options) == 1:
                return self.load(options[0])
        return None

    def find(self, source, part, key):
        path = path_of(source)
        base = stem(source.filepath or source.name)
        if key.startswith('eyehi'):
            wanted = re.sub(r'_eye0$', '_' + key, base)
        else:
            wanted = DIFFUSE.sub('_' + key, base)
        if wanted == base:
            return None
        # UmaViewer can export a shared tail mask with a neutral variant number.
        common = None
        if part == 'tail' and key in ('base', 'ctrl'):
            common = re.sub(r'_\d{4}_' + key + '$', '_0000_' + key, wanted)
        folder = path.parent if path else None
        for name in dict.fromkeys((wanted, common)):
            if not name or name == base:
                continue
            matches = [im for im in bpy.data.images if im != source and im.packed_file
                       and stem(im.filepath or im.name) == name
                       and (path_of(im).parent if im.filepath else None) == folder]
            if len(matches) == 1:
                return matches[0]
            if folder:
                paths = [f for f in self.files(folder) if stem(f.name) == name and f != path]
                if len(paths) > 1:
                    paths = [f for f in paths if f.suffix.casefold() == path.suffix.casefold()]
                if len(paths) == 1:
                    return self.load(paths[0])
        return None

    def maps(self, material, source, part, eyes):
        result = {'diff': self.color(source, 'sRGB')}
        keys = ('eyehi00','eyehi01','eyehi02') if eyes else ('ctrl','shad_c','base','emi')
        for key in keys:
            img = self.find(source, part, key)
            if img and img != source:
                result[key] = self.color(img, 'sRGB' if key == 'shad_c' else 'Non-Color')
            else:
                self.missing.append((material.name, key))
        for key, im in result.items():
            self.assigned.append((material.name, key, im.name))
        return result
