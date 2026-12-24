def is_pillow_available():
    try:
        from PIL import Image, ImageSequence
        return True
    except ImportError:
        return False
