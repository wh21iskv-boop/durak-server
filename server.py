# -*- coding: utf-8 -*-
import random
import string
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

app = FastAPI()

SUITS = ["S", "C", "D", "H"]  # S-пики, C-трефы, D-бубны, H-черви
RANKS = [6, 7, 8, 9, 10, 11, 12, 13, 14]  # 11-В, 12-Д, 13-К, 14-Т


def create_deck():
    deck = [{"suit": s, "rank": r} for s in SUITS for r in RANKS]
    random.shuffle(deck)
    return deck


def can_beat(attack_card, defend_card, trump):
    if attack_card["suit"] == defend_card["suit"]:
        return defend_card["rank"] > attack_card["rank"]
    return defend_card["suit"] == trump


class GameRoom:
    def __init__(self, code):
        self.code = code
        self.players = []
        self.hands = [[], []]
        self.deck = []
        self.trump = None
        self.trump_card = None
        self.table = []
        self.attacker = 0
        self.status = "waiting"
        self.winner = None

    def start_game(self):
        self.deck = create_deck()
        self.trump_card = self.deck[0]
        self.trump = self.trump_card["suit"]
        self.hands = [[], []]
        self.refill_hands()
        min_trumps = []
        for idx in range(2):
            trumps = [c["rank"] for c in self.hands[idx] if c["suit"] == self.trump]
            min_trumps.append(min(trumps) if trumps else 99)
        self.attacker = 0 if min_trumps[0] <= min_trumps[1] else 1
        self.table = []
        self.status = "playing"
        self.winner = None

    def refill_hands(self):
        order = [self.attacker, 1 - self.attacker]
        for idx in order:
            while len(self.hands[idx]) < 6 and self.deck:
                self.hands[idx].append(self.deck.pop())

    def check_winner(self):
        if not self.deck:
            for idx in range(2):
                if len(self.hands[idx]) == 0:
                    self.status = "finished"
                    self.winner = idx

    def get_state_for(self, player_idx):
        return {
            "type": "state",
            "room": self.code,
            "status": self.status,
            "you": player_idx,
            "hand": self.hands[player_idx],
            "opponent_count": len(self.hands[1 - player_idx]),
            "deck_count": len(self.deck),
            "trump": self.trump,
            "trump_card": self.trump_card,
            "table": self.table,
            "is_attacker": self.attacker == player_idx,
            "winner": self.winner,
        }

    async def broadcast_state(self):
        for idx, ws in enumerate(self.players):
            await ws.send_json(self.get_state_for(idx))


rooms: dict[str, GameRoom] = {}


def generate_code():
    while True:
        code = "".join(random.choices(string.digits, k=4))
        if code not in rooms:
            return code


@app.get("/")
def health_check():
    return {"status": "Durak server is running"}


@app.websocket("/ws/{action}/{room_code}")
async def websocket_endpoint(websocket: WebSocket, action: str, room_code: str):
    await websocket.accept()
    room = None
    player_idx = 0

    try:
        if action == "create":
            code = generate_code()
            room = GameRoom(code)
            rooms[code] = room
            room.players.append(websocket)
            player_idx = 0
            await room.broadcast_state()
        elif action == "join":
            if room_code not in rooms:
                await websocket.send_json({"type": "error", "message": "Room not found"})
                await websocket.close()
                return
            room = rooms[room_code]
            if len(room.players) >= 2:
                await websocket.send_json({"type": "error", "message": "Room is full"})
                await websocket.close()
                return
            room.players.append(websocket)
            player_idx = 1
            room.start_game()
            await room.broadcast_state()

        while True:
            data = await websocket.receive_json()
            if room.status != "playing":
                if data.get("cmd") == "restart" and len(room.players) == 2:
                    room.start_game()
                    await room.broadcast_state()
                continue

            cmd = data.get("cmd")
            defender = 1 - room.attacker

            if cmd == "play" and player_idx == room.attacker:
                card = data.get("card")
                if card in room.hands[player_idx]:
                    open_cards = [p for p in room.table if p["defend"] is None]
                    if len(room.table) < 6 and len(open_cards) < len(room.hands[defender]):
                        table_ranks = {p["attack"]["rank"] for p in room.table} | {
                            p["defend"]["rank"] for p in room.table if p["defend"]
                        }
                        if not room.table or card["rank"] in table_ranks:
                            room.hands[player_idx].remove(card)
                            room.table.append({"attack": card, "defend": None})
                            room.check_winner()
                            await room.broadcast_state()

            elif cmd == "defend" and player_idx == defender:
                card = data.get("card")
                pair_idx = data.get("pair_idx", -1)
                if (
                    card in room.hands[player_idx]
                    and 0 <= pair_idx < len(room.table)
                    and room.table[pair_idx]["defend"] is None
                ):
                    attack_card = room.table[pair_idx]["attack"]
                    if can_beat(attack_card, card, room.trump):
                        room.hands[player_idx].remove(card)
                        room.table[pair_idx]["defend"] = card
                        room.check_winner()
                        await room.broadcast_state()

            elif cmd == "bito" and player_idx == room.attacker:
                if room.table and all(p["defend"] is not None for p in room.table):
                    room.table = []
                    room.refill_hands()
                    room.attacker = defender
                    room.check_winner()
                    await room.broadcast_state()

            elif cmd == "take" and player_idx == defender:
                if room.table:
                    for p in room.table:
                        room.hands[defender].append(p["attack"])
                        if p["defend"]:
                            room.hands[defender].append(p["defend"])
                    room.table = []
                    room.refill_hands()
                    room.check_winner()
                    await room.broadcast_state()

    except WebSocketDisconnect:
        if room and room.code in rooms:
            for ws in room.players:
                if ws != websocket:
                    try:
                        await ws.send_json({"type": "error", "message": "Opponent disconnected"})
                    except Exception:
                        pass
            del rooms[room.code]
