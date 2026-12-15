from textual.theme import Theme

# The only place raw colors live. TCSS uses the theme's $variables; Rich
# renderables that cannot see the theme import these names instead.
BACKGROUND = "#1a1b26"
SURFACE = "#1f2335"
BORDER_MUTED = "#3b4261"
GOLD = "#e0af68"
PLAYING_GREEN = "#1db954"
TEXT = "#c0caf5"
TEXT_MUTED = "#737aa2"
ERROR = "#f7768e"
# Gold at 16% and 8% over the background, kept solid so rows never composite.
ROW_HIGHLIGHT = "#3a3331"
ROW_HOVER = "#2a272b"

# Kept for existing imports: the colour that marks the playing track.
ACTIVE_GREEN = PLAYING_GREEN
# Playing green at half strength over the background, for paused bars.
PLAYING_MUTED = "#1c6a3d"

THEME_NAME = "spoti"

THEME_VARIABLES = {
    "text": TEXT,
    "text-muted": TEXT_MUTED,
    "foreground-muted": TEXT_MUTED,
    "border-muted": BORDER_MUTED,
    "playing": PLAYING_GREEN,
    "playing-muted": PLAYING_MUTED,
    "active-green": PLAYING_GREEN,
    "row-highlight": ROW_HIGHLIGHT,
    "row-hover": ROW_HOVER,
    "border": GOLD,
    "border-blurred": BORDER_MUTED,
    "block-cursor-background": ROW_HIGHLIGHT,
    "block-cursor-foreground": TEXT,
    "block-cursor-blurred-background": ROW_HOVER,
    "input-cursor-background": GOLD,
    "input-selection-background": f"{GOLD} 30%",
    "scrollbar": BORDER_MUTED,
    "scrollbar-hover": TEXT_MUTED,
    "scrollbar-active": GOLD,
    "footer-key-foreground": GOLD,
    "footer-description-foreground": TEXT_MUTED,
}

SPOTI_THEME = Theme(
    name=THEME_NAME,
    primary=GOLD,
    secondary=TEXT_MUTED,
    accent=GOLD,
    warning=GOLD,
    error=ERROR,
    success=PLAYING_GREEN,
    foreground=TEXT,
    background=BACKGROUND,
    surface=SURFACE,
    panel=SURFACE,
    dark=True,
    variables=THEME_VARIABLES,
)
