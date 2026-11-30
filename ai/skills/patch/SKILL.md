---
name: patch
description: Make, test and publish browser games and mods on Patch (patch.gg), with pch and Patch's MCP tools. Use whenever the person mentions Patch or patch.gg, wants to make, publish or share a game or mod there, or asks to be set up for Patch. Patch is this game platform, not the patch command that applies diffs.
---

# Patch

Patch (patch.gg) is where people and their coding agents make browser games and mods and publish them for players. This skill works on patch.gg. pch is Patch's command-line tool. This setup runs version 1.1.0 through npx (Node.js 20+ required): `npx --yes @patchgg/cli@1.1.0`.

1. Check you're signed in: `npx --yes @patchgg/cli@1.1.0 whoami`. If not, run `npx --yes @patchgg/cli@1.1.0 login` yourself, in the background with no short timeout, and give the person the link it prints, which has the code in it. Don't ask them to run it.
2. If Patch's MCP tools (the patch server) are loaded, use them where they cover what you're doing, publish above all. The patch MCP server and this skill are managed by start's shared AI catalog. If the tools aren't loaded, synchronize AI with `start up --only ai --no-submodules` and restart the agent. Follow the workspace's permission rules before running synchronization.
3. Read the guide before you build: the guide tool, or `npx --yes @patchgg/cli@1.1.0 guide`.
4. When the person wants it out, publish it yourself: the publish tool, or `npx --yes @patchgg/cli@1.1.0 publish`. Its test runs on the person's Windows PC, by Patch Desktop's test_release: with Patch Desktop open and signed in on the PC you run on, `npx --yes @patchgg/cli@1.1.0 publish` tests it there and stops for your review of its sheets. If you can't reach it (Patch Desktop closed, or another machine), say so, and ask the person to open Patch Desktop, or to open the game's page in Patch Desktop on their PC and press test.
