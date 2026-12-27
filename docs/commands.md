# Command reference

107 commands, grouped by what they do. Most commands are self-explanatory from the name; details below only where the behavior needs explaining.

## Music

| Command | Usage |
|---|---|
| `/search` | search YouTube, pick a result from buttons |
| `/play` | queue a track or playlist URL, starts playback |
| `/playlist` | queue every track from a playlist URL |
| `/mood`, `/randomsong` | let the bot pick for you |
| `/queue` | current queue |
| `/now` | what's playing |
| `/skip` | skip the current track; the queue keeps playing |
| `/clear` | empty the queue |
| `/shuffle` | shuffle remaining queue |
| `/remove` | remove one entry from the queue |
| `/history` | last tracks played in this chat |
| `/favorite`, `/unfavorite`, `/favorites` | save and list tracks per user |
| `/lyrics` | lyrics lookup for the current track |
| `/download` | send the current track as a file |
| `/discover` | pull a random track from a channel |
| `/status` | worker and download status |

Playback is serialized per chat: one worker task downloads and sends track by track. `/skip` presses are remembered and applied the moment the current download finishes, so skipping never throws away the rest of the queue.

## Economy

| Command | Usage |
|---|---|
| `/daily` | daily coins, streak bonus for consecutive days |
| `/work` | cooldown-gated coins |
| `/beg` | small random coins |
| `/pay` | transfer coins to another user (reply target) |
| `/balance` | your wallet |
| `/leaderboard`, `/top`, `/toptracks` | rankings |
| `/level`, `/profile`, `/id`, `/info` | stats |
| `/shop`, `/buy`, `/inventory` | items |
| `/wrapped` | your listening stats |

Every coin operation is a guarded single-statement write, so racing commands can't double-claim a reward or spend coins twice.

## Fun and games

`/blackjack`, `/slot`, `/dice`, `/flip`, `/rps`, `/chess`, `/trivia`, `/quizbattle`, `/riddle`, `/8ball`, `/truth`, `/dare`, `/wyr`, `/guess`, `/hangman`, `/wordchain`, `/mathrace`, `/typingrace`, `/reaction`, `/bomb`, `/squid`, `/meme`, `/joke`, `/quote`, `/fact`, `/compliment`, `/roast`, `/love`, `/ship`, `/horoscope`, `/wiki`

`/giveaway`, `/lottery`, `/wheel`, `/poll`, `/timer`, `/remind` for chat events.

## Groups (admins only)

| Command | Usage |
|---|---|
| `/rules`, `/setrules` | view and set chat rules |
| `/welcome`, `/setwelcome`, `/setphoto`, `/gif` | welcome config |
| `/warn`, `/warns`, `/warnings`, `/resetwarns`, `/unwarn` | warning system |
| `/mute`, `/unmute`, `/kick`, `/ban`, `/unban` | moderation |
| `/promote`, `/demote` | staff changes |
| `/purge` | bulk delete up to 100 messages |
| `/pin`, `/unpin`, `/unpinall` | pins |
| `/lock`, `/unlock` | chat permissions |
| `/slowmode` | set slowmode seconds |
| `/antispam` | toggle antispam guard |
| `/filter`, `/filters`, `/delfilter` | word filters |
| `/notes`, `/save`, `/del`, `/get` | notes |
| `/staff`, `/admins`, `/groupinfo`, `/grouphelp`, `/report` | info tools |

## Misc

`/start`, `/menu`, `/help`, `/commands`, `/version`, `/fonts`, `/font`, `/img`, `/gif`, `/discover`, `/focus`, `/stopfocus`, `/events`, `/event`, `/verify`, `/invite`
