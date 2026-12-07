"""OhMyZZZ's wiring of the Scanner OCR component to its game data.

scanner_ocr is OhMyZZZ-Scanner's OCR component, shipped here as a pinned copy (scanner_ocr.lock.json, kept by
scripts/sync_scanner_ocr.py): scanner_ocr.adapter reaches into OneDragon's installed scanner (inventory_scan),
scanner_ocr.data fits its suit dictionary and wearer portraits to game data, scanner_ocr.owner reads a wearer
badge. The game data is this plugin's game_data, given to the component here.

    open_scanner(ctx, account, group)   the one way the plugin gets the scanner: its screen areas in place and its
                                        data prepared; every read of the warehouse through it starts from there
    prepare(scanner)                    fit an opened scanner to game_data again
"""
from . import game_data
from .scanner_ocr import adapter, data


def prepare(scanner):
    data.prepare(scanner, game_data)


def open_scanner(ctx, account, group=adapter.SETTINGS_GROUP):
    scanner = adapter.open_scanner(ctx, account, group)
    prepare(scanner)
    return scanner
