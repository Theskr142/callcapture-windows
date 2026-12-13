"""Local transcription preferences shared by the settings window and worker."""

from pathlib import Path

from install_model import MULTILINGUAL_FILES, MULTILINGUAL_SIZES, verify


# The pinned base tokenizer has 99 language tokens. Cantonese (yue) requires
# a different model. English explicitly selects the original small.en model.
LANGUAGES = {
    'en': 'English', 'auto': 'Detect automatically',
    'af': 'Afrikaans', 'sq': 'Albanian', 'am': 'Amharic', 'ar': 'Arabic',
    'hy': 'Armenian', 'as': 'Assamese', 'az': 'Azerbaijani', 'ba': 'Bashkir',
    'eu': 'Basque', 'be': 'Belarusian', 'bn': 'Bengali', 'bs': 'Bosnian',
    'br': 'Breton', 'bg': 'Bulgarian', 'my': 'Burmese', 'ca': 'Catalan',
    'zh': 'Chinese', 'hr': 'Croatian', 'cs': 'Czech', 'da': 'Danish',
    'nl': 'Dutch', 'et': 'Estonian', 'fo': 'Faroese', 'fi': 'Finnish',
    'fr': 'French', 'gl': 'Galician', 'ka': 'Georgian', 'de': 'German',
    'el': 'Greek', 'gu': 'Gujarati', 'ht': 'Haitian Creole', 'ha': 'Hausa',
    'haw': 'Hawaiian', 'he': 'Hebrew', 'hi': 'Hindi', 'hu': 'Hungarian',
    'is': 'Icelandic', 'id': 'Indonesian', 'it': 'Italian', 'ja': 'Japanese',
    'jw': 'Javanese', 'kn': 'Kannada', 'kk': 'Kazakh', 'km': 'Khmer',
    'ko': 'Korean', 'lo': 'Lao', 'la': 'Latin', 'lv': 'Latvian',
    'ln': 'Lingala', 'lt': 'Lithuanian', 'lb': 'Luxembourgish', 'mk': 'Macedonian',
    'mg': 'Malagasy', 'ms': 'Malay', 'ml': 'Malayalam', 'mt': 'Maltese',
    'mi': 'Maori', 'mr': 'Marathi', 'mn': 'Mongolian', 'ne': 'Nepali',
    'no': 'Norwegian', 'nn': 'Norwegian Nynorsk', 'oc': 'Occitan', 'ps': 'Pashto',
    'fa': 'Persian', 'pl': 'Polish', 'pt': 'Portuguese', 'pa': 'Punjabi',
    'ro': 'Romanian', 'ru': 'Russian', 'sa': 'Sanskrit', 'sr': 'Serbian',
    'sn': 'Shona', 'sd': 'Sindhi', 'si': 'Sinhala', 'sk': 'Slovak',
    'sl': 'Slovenian', 'so': 'Somali', 'es': 'Spanish', 'su': 'Sundanese',
    'sw': 'Swahili', 'sv': 'Swedish', 'tl': 'Tagalog', 'tg': 'Tajik',
    'ta': 'Tamil', 'tt': 'Tatar', 'te': 'Telugu', 'th': 'Thai',
    'bo': 'Tibetan', 'tr': 'Turkish', 'tk': 'Turkmen', 'uk': 'Ukrainian',
    'ur': 'Urdu', 'uz': 'Uzbek', 'vi': 'Vietnamese', 'cy': 'Welsh',
    'yi': 'Yiddish', 'yo': 'Yoruba',
}


def validate(settings):
    """Extract only speech preferences. A missing preference uses its legacy default."""
    if not isinstance(settings, dict):
        raise ValueError('Invalid transcription settings.')
    language = settings.get('language', 'en')
    if not isinstance(language, str) or language not in LANGUAGES:
        raise ValueError('Choose a supported transcription language.')
    labels = settings.get('track_labels', False)
    if not isinstance(labels, bool):
        raise ValueError('Choose whether to label audio tracks.')
    words = settings.get('vocabulary', '')
    if not isinstance(words, str) or len(words.strip()) > 400:
        raise ValueError('Use up to 400 characters for custom vocabulary.')
    words = ' '.join(words.split())
    if not words.isprintable() or '<|' in words:
        raise ValueError('Use plain text for custom vocabulary.')
    return {'language': language, 'track_labels': labels, 'vocabulary': words}


def model_path(home, language):
    model = Path(home) / 'model'
    return model if language == 'en' else model / 'base'


def verified_base(directory, verify_hashes=True):
    try:
        if any(folder.is_symlink() or folder.is_junction() for folder in (directory.parent, directory)):
            return False
        for name, digest in MULTILINGUAL_FILES.items():
            path = directory / name
            if path.is_symlink() or not path.is_file() or path.stat().st_size != MULTILINGUAL_SIZES[name]:
                return False
            if verify_hashes and not verify(path, digest):
                return False
        return True
    except OSError:
        return False


def multilingual_ready(home, verify_hashes=False):
    return verified_base(model_path(home, 'auto'), verify_hashes)
