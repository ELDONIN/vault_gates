"""Единый реестр расширений и форматов стадий (единственный источник правды)."""

from __future__ import annotations

# Категории медиа
IMAGE_EXTS = {
    "jpg", "jpeg", "jxl", "png", "gif", "bmp", "tiff", "tif",
    "webp", "heic", "heif", "avif", "cr2",
}
VIDEO_EXTS = {
    "mp4", "mkv", "avi", "mov", "wmv", "flv", "m4v", "mpg",
    "mpeg", "webm", "ts", "m2ts", "3gp", "3g2", "ogv",
}
AUDIO_EXTS = {
    "mp3", "flac", "wav", "m4a", "aac", "ogg", "opus",
    "wma", "aiff", "alac",
}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS

# Входные расширения стадий конвертации
JXL_INPUT_EXTS = {"jpg", "jpeg", "png", "bmp", "tif", "tiff", "webp"}
WEBP_INPUT_EXTS = {"jpg", "jpeg", "png", "bmp", "tif", "tiff", "webp", "jxl"}
OPUS_INPUT_EXTS = {"mp3", "flac", "wav", "m4a", "aac", "ogg", "wma", "aiff", "alac"}
MKV_INPUT_EXTS = {
    "mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v",
    "mpg", "mpeg", "ts", "m2ts", "ogv", "3gp", "3g2",
}
PHOTO_PDF_EXTS = {"jpg", "jpeg", "png", "bmp", "tif", "tiff", "webp"}
# Фото для раскладки по EXIF в !05_jpeg_sort: только JPEG и JPEG XL,
# остальные изображения и не-медиа попадают в not_jxl
JPEG_SORT_PHOTO_EXTS = {"jpg", "jpeg", "jxl"}

# Целевые расширения конвертации
OUTPUT_EXTS = {"jxl", "webp", "opus", "mkv"}

# Реестр стадий: имя этапа -> входные расширения
STAGE_INPUTS = {
    "jxl": JXL_INPUT_EXTS,
    "webp": WEBP_INPUT_EXTS,
    "opus": OPUS_INPUT_EXTS,
    "mkv": MKV_INPUT_EXTS,
    "pdf": PHOTO_PDF_EXTS,
}
