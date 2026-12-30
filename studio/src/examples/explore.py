from purple import *

# A world to walk around and see who's there. The door goes to a cave.
# To make it a game, paint some stars on the maps to find, and a home that opens once they're all found.

# The world's maps, one letter a square, 26 across and 12 down: Y is where the hero starts. A number is a door, and
# it leads to the other door with the same number: put a 1 on two maps and the hero can walk between them.
WORLD = {
    "Outside": [
        "TTTTTTTTTTTTTTTTTTTTTTTTTT",
        "T.........T..............T",
        "T..L......T.....~~~......T",
        "T.L..L....T....~~~~~.D...T",
        "T....F.........~~~~~.....T",
        "T..........Y....~W~......T",
        "TTTTT..TTTTT.............T",
        "T..........T.......TTTTTTT",
        "T...1......T.............T",
        "T................P.......T",
        "T..........T...L....L....T",
        "TTTTTTTTTTTTTTTTTTTTTTTTTT",
    ],
    "Cave": [
        "RRRRRRRRRRRRRRRRRRRRRRRRRR",
        "R1,,,,,,RR,,,,,,,,,,,N,,,R",
        "R,,,,,,,RR,,,,RRRR,,,,,,,R",
        "R,,,,,,,,,,,,,RRRR,,,,,,,R",
        "RRRR,,,,,,,,,,,,,,,,RRRRRR",
        "R,,,,,,,RRRRR,,,,,,,,,,,,R",
        "R,,B,,,,R,,,,,,,,,,,,,,,,R",
        "R,,,,,,,R,,,~~~~,,,,,,,,,R",
        "R,,M,,,,,,,,~~~~,,,,,,,,,R",
        "RRRRRR,,,,,,,,,,,,RRRRRRRR",
        "R,,,,,,,,,,,,,,,,,,,,,,,,R",
        "RRRRRRRRRRRRRRRRRRRRRRRRRR",
    ],
}
# Everything in the world, by its letter on the maps: how it looks (an emoji, one of your photos, or a color), what it
# is, and what it says. It is a wall, ground to walk on, something to pick up, something to find, a friend, home, or a
# door. A friend says its words out loud when the hero bumps into them. Things to pick up are just for fun. Things to
# find are counted along the top once some are on a map, and home opens when they're all found.
# Labels: letter, looks like, it is, it says
THINGS = {
    "T": ("🌳", "wall", ""),
    "R": ("🪨", "wall", ""),
    "~": ("#4677b0", "wall", ""),
    ",": ("#5c4b3b", "ground", ""),
    "L": ("🌼", "pick up", ""),
    "M": ("🍄", "ground", ""),
    "F": ("🦊", "friend", "Hello! There's a cave through the door."),
    "D": ("🦆", "friend", "Quack! I love this pond."),
    "W": ("🐳", "friend", "Splash! The water is lovely today."),
    "P": ("🐰", "friend", "Hop, hop! Pick any flowers you like."),
    "B": ("🦇", "friend", "Squeak! The door goes back outside."),
    "N": ("🐻", "friend", "Yawn! I was having a nap."),
    "1": ("🚪", "door", ""),
    "*": ("⭐", "find", ""),
    "H": ("🏠", "home", ""),
}
# The grass's two colors.
GROUND = ("#4a8a50", "#4f9154")
# The hero, drawn square by square: each letter is one of the hero's colors, and . is see-through.
HERO = [
    "..HHHH..",
    ".HSSSSH.",
    "..SKSK..",
    "..SSSS..",
    ".BBBBBB.",
    "S.BBBB.S",
    "..B..B..",
    "..K..K..",
]
# The hero's colors, by the letter that paints them on the hero.
# Labels: letter, name, color
HERO_COLORS = {"H": ("hair", "#3b2466"), "S": ("skin", "#a678d8"), "K": ("eyes and shoes", "#222222"), "B": ("shirt", "#e44444")}
# An emoji or one of your photos to be the hero instead of the drawing, or nothing to use the drawing.
HERO_PICTURE = ""
# How many squares a second the hero walks while an arrow is held, 2 to 15.
SPEED = 8
# The drum when something is found or picked up: one of Purple's drums, one of your sounds, or none.
FIND_SOUND = ""
# The drum when the hero goes through a door, or none.
DOOR_SOUND = ""
# The drum when the hero bumps into a wall, or none.
BUMP_SOUND = ""
# The drum when the hero gets home, or none.
HOME_SOUND = ""

hero = HERO_PICTURE or pixels(HERO, {letter: color for letter, (_, color) in HERO_COLORS.items()})
moves = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
# Every square of every map, by (map, x, y).
spots = {(name, c, r): ch for name, rows in WORLD.items() for r, row in enumerate(rows) for c, ch in enumerate(row)}
# A door numbered 2, 3, and so on looks like door 1 unless THINGS gives it a look of its own.
door = next((look for letter, (look, _, _) in THINGS.items() if letter.isdigit()), "🚪")


# How a square looks, what it is, and what it says. Past a map's edge is a wall.
def what(ch):
    if ch in THINGS:
        return THINGS[ch]
    if ch and ch.isdigit():
        return (door, "door", "")
    return (None, "ground", "") if ch else (None, "wall", "")


finds = {spot for spot, ch in spots.items() if what(ch)[1] == "find"}
all_found = "All found! Home is open." if any(what(ch)[1] == "home" for ch in spots.values()) else "All found!"
prize = next((look for look, kind, _ in THINGS.values() if kind == "find" and isinstance(look, str)), "⭐")
game = state(at=next(s for s, ch in spots.items() if ch == "Y"), taken=set(), held_for=0, in_door=False)


# The ground under every square: its own color, or "." for grass. Under an emoji it's whatever is beside it most, so a
# whale in a pond has water around it and a rock in a cave has cave. In a tie, the ground there's less of wins.
def grounds():
    under = {}
    for spot, ch in spots.items():
        look = what(ch)[0]
        if ch == "." or (isinstance(look, str) and look.startswith("#")):
            under[spot] = "." if ch == "." else look
    known = list(under.values())
    amount = {g: known.count(g) for g in set(known)}
    new = under
    while new:
        new = {}
        for name, x, y in spots.keys() - under.keys():
            near = [under[s] for dx, dy in moves.values() if (s := (name, x + dx, y + dy)) in under]
            if near:
                new[name, x, y] = max(near, key=lambda g: (near.count(g), -amount[g]))
        under.update(new)
    return under


under = grounds()


# Draws the map the hero is on. Redrawing every square is fine: Purple only shows what changed.
def show_map():
    name, x, y = game.at
    grid.clear()
    for r, row in enumerate(WORLD[name]):
        for c, ch in enumerate(row):
            look = None if (name, c, r) in game.taken else what(ch)[0]
            color = isinstance(look, str) and look.startswith("#")
            floor = under.get((name, c, r), ".")
            grid.floor.set(c, r, GROUND[(c + r) % 2] if floor == "." else floor)
            if look and not color:
                grid.set(c, r, look)
    grid.set(x, y, hero)
    count = f"{len(finds & game.taken)} of {len(finds)}" if finds - game.taken else all_found
    status(f"{prize} {count}" if finds else "")


def sound(name):
    if name:
        drum(name)


# The hero stands in a door for a moment, then comes out of the other door. A soft ring, the ground's own color
# made lighter, is around them both times, until the next step, so it's easy to see where they went.
def stand(spot):
    game.at = spot
    show_map()
    _, x, y = spot
    grid.cursor(x, y, color=mix(grid.floor.get(x, y), "#ffffff"))


def come_out(spot):
    game.in_door = False
    stand(spot)


def step(dx, dy):
    if game.in_door:
        return
    name, x, y = game.at
    spot = (name, x + dx, y + dy)
    here = spots.get(spot, "")
    _, kind, words = what(here)
    if kind == "friend":
        if words:
            say(words)
            status(words)
        return
    if kind == "wall" or (kind == "home" and finds - game.taken):
        return sound(BUMP_SOUND)
    if kind in ("find", "pick up") and spot not in game.taken:
        game.taken.add(spot)
        sound(FIND_SOUND)
    if kind == "door":
        sound(DOOR_SOUND)
        game.in_door = True
        other = next((s for s, ch in spots.items() if ch == here and s != spot), spot)
        after(0.3, lambda: come_out(other))
        return stand(spot)
    game.at = spot
    show_map()
    if kind == "home":
        sound(HOME_SOUND)
        game_over("You made it home! Press a key to walk again.")


def on_key(key):
    if key in moves:
        game.held_for = 0
        step(*moves[key])


# on_key takes the first step. Holding the arrow a moment longer keeps walking, a step each time walk()
# runs, so a quick tap is still just one step.
def walk():
    key = next((k for k in moves if held(k)), None)
    game.held_for = game.held_for + 1 if key else 0
    if game.held_for > 2:
        step(*moves[key])


# The floor's colors touch, so grass and water look like a map instead of tiles.
grid.floor.join()
show_map()
every(1 / SPEED, walk)
