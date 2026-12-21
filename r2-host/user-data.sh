#!/bin/bash
# T04: auto start Luanti on boot (Amazon Linux 2023). Runs once at first boot.
# After reboots, systemd starts docker and --restart unless-stopped brings the container back.
set -eux
BASE=/opt/luanti
IMAGE=ghcr.io/luanti-org/luanti:latest
dnf install -y docker git
systemctl enable --now docker
mkdir -p $BASE/data/.minetest/worlds $BASE/config $BASE/games $BASE/mods
[ -d $BASE/games/minetest_game ] || git clone --depth 1 https://github.com/luanti-org/minetest_game.git $BASE/games/minetest_game
cat > $BASE/config/minetest.conf <<'CONF'
server_name = G4 Luanti Warmup
server_description = Group 4 warmup server
port = 30000
max_users = 40
default_game = minetest_game
server_announce = false
creative_mode = true
enable_damage = false
CONF
chown -R 30000:30000 $BASE/data
docker rm -f luanti || true
docker run -d --name luanti --restart unless-stopped -p 30000:30000/udp -v $BASE/config:/etc/minetest:ro -v $BASE/data:/var/lib/minetest -v $BASE/games:/var/lib/minetest/.minetest/games:ro -v $BASE/mods:/var/lib/minetest/.minetest/mods:ro $IMAGE --config /etc/minetest/minetest.conf --gameid minetest_game --worldname world
