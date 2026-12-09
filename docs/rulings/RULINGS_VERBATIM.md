# Shivam's rulings in his own words (append-only, never edited or trimmed)

Each entry: date, the rule as recorded in `tasks/RULINGS.md`, and Shivam's words as he gave them. `python -m
reality_engine.scripts.ruling add ... --quote "<his words>"` appends here. Earlier rulings: `docs/rulings/RULINGS_full_2026-11-08.md`
and `docs/rulings/RULINGS_FULL.md` (every earlier wording).

## 2026-11-26 | Reasoning ladder
Rule: errands -> gemini-worker Gemma 4 31B/26B if quick; harder -> DeepSeek off-peak, agy Hydrogen in peak; DeepSeek
weak or failing rounds -> Hydrogen high; higher reasoning/review -> Opus medium; hardest only -> Neon 4 high/xhigh,
sparingly.
> so here is the standing rule in terms of reasoning now, running simple errands go to gemini mcp worker which can run
> gemini 4 31B or 26B models if they are responding and quick enough -> running slightly higher reasoning tasks on
> deepseek if it's off peak and hydrogen if it's peak time -> even if if's off peak and deepseek's output quality is
> not good enough or failing repeatedly rounds then use hydrogen high -> if it needs even higher reasoning and review
> then do it yourselves (Opus at medium) -> for even higher reasoning/review tasks use Neon 4 high or xhigh (use it
> sparsingly when even you can figure out the work)

## 2026-11-26 | Question search on Flash 3.8, Neon on the agy account
> don't use argon, use 3.8 flash while it lifetime isn't ending for searching questions
> you can set up Neon on the same account on which current agy is running now

## 2026-11-26 | gemini-worker limits
> gemini worker mcp is built but hydrogen and other models won't be much useful there as requests per day are 20
> only, Gemini 4 31B is only useful with good enough limits

## 2026-11-26 | Never block reading
Rule: all doc types read and load; a graded sample >10% W+J loads unverified; block only if >10% of the database is
corrupt; Claude reviews and improves.
> go ahead, from now onwards you don't cockblock the readings, you just keep a watch on how to improve the database
> already present and the ones that are yet to be built, pehle system banne toh de, tu 4 mhine se 100 bricks m 2
> kharab hai bolke poora ghar hi nhi banne de rha hai 4 mhine se sasura. Aage se khali consultancy and review and
> improvement ka kaam kar blocking ka kaam tbhi jab 10% se jyada database corrupt hojaye

## 2026-11-26 | The database is never final
> since there are new models dropped every other week on opencode go and other gateways it's not like that the
> database is gonna be set in stone, we can keep on reviewing adding enhancing deleting modifying parts of the
> database all the time, plan the architecture with that in mind. It's not gonna be a one time setup and is a
> continous process and same goes for retrieval and analyses tools and methods

## 2026-11-26 | Read provenance on every row
Rule: rows store read_model, read_gateway, read_harness, prompt_fp, read_at.
> इसमें उसका नाम भी लिख लेना जिस एआई मॉडल ने रीड किया है डेटाबेस, तो पता रहेगा कि हमने कौन से मॉडल से रीड करवाया था,
> कौन सी डेट को रीड करवाया था ... अलग से एंट्री दो कॉलम्स की कि कौन से मॉडल ने रीड किया था, कौन से गेटवे से रीड हुआ था।
> ओपन कोड गो था, ओपन कोड जेन था, किलो गेटवे था कि कोई और गेटवे था, कौन सा हार्नेस था ... दिस इज लाइक अ मेटा डेटा।
> ... जब आगे सस्ते हो जाएंगे और मॉडल्स ... हम पूरा डेटाबेस को रिवैम्प कर पाएंगे आराम से। इसीलिए रॉ डेटाबेस हमने
> स्टोर करके रखा हुआ है गूगल ड्राइव में

## 2026-11-26 | Two copies of every capped file; skills for the rules
> you create skills for all these, so it is easier for us to load skills directly ... since markdown files become
> bigger, you cut out them and dilute the messages to keep it under the 8,000 character limits. I don't want that.
> Going forward, you maintain two separate copies of the markdown files, one for you to read into each session, and
> another for the whole toolings. So whenever we need to look at the exact set rules earlier, you have the copy handy.

## 2026-11-26 20:30 | Stop operations by 08:00 IST Fri 27 Nov, then cleanup only (one-time, T-245)
Rule: all operations stop by 08:00 IST Fri 27 Nov (Eagle stops hy4 loops 07:45, Wolf fallback 08:00); afterwards only
cleanup - data-heavy files to Drive, keep essentials on the MSI - so it runs as a lean cloud box from 10:00.
> After EOD today, Start uploading the raw sources onto gdrive and wrapping up everything on the cloud. so that by 10 am
> IST tomorrow, we are good to close this laptop and it stays as a cloud box from remote desktop by my hyderabad
> computer. Leave the data onto the cloud reast scripts and other environment variables can be kept, just that the data
> heavy files are moved on Gdrive so the SSD and HDD remains lean on the laptop by 10 am friday IST
> ok, stop the operations by 8 am IST tomorrow and focus the energy afterwards, on cleaning the operations and only
> keeping the essentials on this machine

## 2026-11-27 01:50 | raw\user_research to Drive too (replaces "kept local", 7 Nov)
Rule: `raw\user_research` (member videos, screen recordings; 814 files, 32.8 GB) is uploaded and hash-checked like all raw.
> Krde upload isko bhi

## 2026-11-27 11:15 | Grade steady outputs every 5th checkpoint (T-246)
Rule: an hy4 output whose last 2 grades passed (today transcripts, decks) is graded every 5th checkpoint; annual reports, results and anything just fixed or failing are graded at every checkpoint.
Wolf's recommendation he answered: "grade every 5th checkpoint for transcripts and decks, and every checkpoint for annual reports and results. Shall I set that up?"
> Ok, you have 30 min to update code and push merge

## 2026-12-03 (Data and machines; Models and keys)
- "No, I meant what was the last command on MSI laptop, This device (Perfect Machine) is going to be my main workstation going forward and Vaibhav's and MSI are helpers now"
- "Start it and treat the laptop(s) MSI and Vaibhav as optional boxes that can be used whenever online"
- "Also you can use AGY's Quota as well Since I believe you can start new sessions by your own and Orchestrate"
- "Opencode go has stopped serving HY4 Flash as free now"
- "Going forward, we will use T3 Code directly wherever possible instead of Powershell commands straight ... we have Claude, Opencode and Agy authentications handy on T3"

## 2026-12-04 (Models and keys: Go key 2)
- "use the other opencode go key that is there" (Go key 1's subscription ended: payment method needs authorization)
- "I will sign in to kilo tomorrow"
- (4 Dec, on Beam Contributor / Iceman Contributor being free in exchange for training on our prompts and outputs) "it's fine"

## 2026-12-04 (Data and machines: local models, speech)
- "No, let the Bonsai thing rest as it eats a hell lot of RAM of this PC ... it is drawing a lot of power, prompting my UPS to shut down ... my PC goes into force shutdown"
- "We can run smaller models perhaps only the image to text or speech to text models"
- "there would be other speech to text models as well, I mainly need, Hindi, English and Hinglish"
- (asked where Hindi/Hinglish audio should come from) "mp3 audio recordings bhi toh padi rehti hai company websites par khi khi, waha se nikal le"
- (asked how Hindi words should be written) "Roman Hinglish"

- 2026-12-05 (T-253, laptop move; filed as T-250 on the laptop, renumbered in the pc/main merge): "let's move our whole operation to the laptop for a month and we will use the PC as a helper instead okay? Since the RAM is main bottleneck and GPU isn't gonna help much anyways, we will use Laptop as our primary workstation. let go of dsh, agy and other stuff, we will use T3 code and orchestrate the agy, claude, opencode and other through it only | for running errands, use free models of opencode go, gemma is being retired | opencode inside T3 | keep it | Parallelize the work wherever possible, I don't want any more delay than the work which can't be avoided or worked around due to the laws of physics."

## 2026-12-05 (Models and keys: OpenCode Go key; replaces "Go key 1 only" (14 Nov) and "Go key 2 for every call" (4 Dec))
- "you misunderstood my rule, it was to use whichever one that is answering at the moment, I keep shuffling the keys subscription each month to keep the accounts alive hence, at any given month the key can be rotated to another whichever is answering"

## 2026-12-05 (Models and keys: reading models)
- "use the free ones from Kilo which have passed the test (see other threads to know which models+gateways+harness to choose)" (HY4 Flash is no longer free on Go)
- DeepSeek jobs may be started when needed (relayed by the orchestrating session; not his exact words)

- 2026-12-05 (T-253, DeepSeek hours): "let's keep the off-peak rule, we will use Antigravity through T3 on peak timings"
- 2026-12-05 (T-247): "close"
- 2026-12-05 (T-253, Antigravity Neo): "no, you can use hydrogen models as well on high, if it doesn't get the job done then use Neon at medium. This account has generous limits"
- 2026-12-05 (T-253, how long the move lasts and stale docs): "update the documents in such a way that they remember this for at least a month. So let's say 10th of January, they remember where to run the shops ... The DSX workers say server failed to connect in this session, which I did not even need, and I have told you like couple of times earlier as well, but you still point, which means the docs are not updated" (voice-typed: "shops" = jobs, "DSX" = dsh)
- 2026-12-05 (T-253, after the end-to-end check): "yes, archive them" (stale T3 projects) | "stop the servers" | "sleep setting is updated, Telegram ka use perfect machine ke through kr lena, aur kuch?" (use Telegram through Perfect Machine) | "go ahead" (merge AR r7, swap results on the laptop, fix the 8 AR rows)

## 2026-12-05 (Goal and scope: factor studies are the core; the database is good enough)
- "जब ये करंट वर्क हो जाए, then I would want you to start the factor studies again, because this is the main crux of our whole study, and database banana was a part of it, but not the entire thing. तो जब ये काम हो जाए उसके बाद अपने को फैक्टर स्टडी चालू करनी है. काय समझा? और फैक्टर स्टडी में ज़्यादा टाइम देना अपने को बजाय डेटाबेस बनाने में. डेटाबेस जैसा बन रहा है वैसा ठीक है. Models are getting smarter nowadays and they will start picking up the work. जितना हम मैनुअली उसको ऑप्टिमाइज करने की कोशिश कर रहे हैं उतनी जरूरत नहीं पड़ेगी गोइंग फॉरवर्ड इन नेक्स्ट 2-3 months. So now the mindset is such that if you can find the things from the database, or let's say Gemini for hydrogen can find the things from the database, or Gemini for neon at medium can find the things from the database, it's good enough. I don't want DeepSeek to go and find out everything. DeepSeek will also maybe in some time release its own smarter model, which will basically reduce our whole work to ashes. So instead of that, let's focus our efforts now into factor study and how each information is processed into the market, in the pricing, how fast, and by what magnitude. This is our core crux of the whole objective, I say."

## 2026-12-05 (How we work: heartbeat)
- "I know that mostly all of the harnesses keep the cache warm for at least 60 minutes before dumping it out of KV cache. So let's set a heartbeat for T3 codes as well, mandatory for any unsettled or working thread. To keep the cache warm, and that's why start a heartbeat every 55 minutes. It is also a standing rule"

## 2026-12-08 (Telling Shivam: plain replies, caveman removed)
- "you need to work on your communication style, deactivate & delete /caveman across all models, harnesses and devices"
- (on being asked to decide the security master rebuild) "explain in more detail first"

## 2026-12-09 | Models and keys
Rule: Until 15 Dec (9 Dec): most work on Muse Ember 1.1 free (OpenCode `kilo/meta/muse-ember-1.1:free`; Muse Code CLI); no DeepSeek; orchestrator Opus medium or Hydrogen xhigh (agy Neo/SV); RAM and usage free, parallelise.
> So there is a new model, Muse Ember 1.1, that is free on Open Code and if we use Muse Code CLI, it is free on there as well. So my plan is to use it on both Open Code and Muse Code. For the week, it is free till December 15th. Let's use the most of it. And any orchestration has to go, we can use it, but majority of the tasks are going to go through Muse Ember 1.1. DeepSeek we will not use, we will keep it for later December 15th case. So yeah, the standing rules have changed on the model hierarchy I have told you. Orchestrator will be Opus 5.5 or Gemini 4 Hydrogen at extra high, either through anti-gravity Neo or anti-gravity SV. Opus 5.5 will be running at medium. And let's go baby, let's go. Use the make of most of it now. We have full RAM free, we have unlimited model usage as well for the rest of the week. This is basically a game changer for us.

## 2026-12-09 | How we work
Rule: Full authority (9 Dec): Claude merges and pushes main on its own judgement after tests, docs and push_scan pass.
> Also, I am giving you full authority over the project now, so you can merge and push on your own accord as well.

## 2026-12-09 | Models and keys
Rule: Until 15 Dec the orchestrator is Gemini 4 Hydrogen high (Antigravity Neo or SV) or Sonnet 5.5 high; no Opus and no Neon as orchestrator (corrects the same day's Opus medium / Hydrogen xhigh wording).
> Also, the orchestrator models are Gemini for hydrogen at high and Sonnet 5.5 PD at high. No Opus or Neon as orchestrator till Dec 15

## 2026-12-09 | Models and keys
Rule: Muse Ember runs at max effort on every device, harness and gateway (OpenCode Zen/Go, Kilo, Muse Code).
> Run it on Max everywhere for every gateway. Be it Kilo, Open Go or Meta. The effort level should be max for every device, harness, and gateway.

## 2026-12-09 | Models and keys
Rule: Kilo is not used for Muse Ember; direct providers only (OpenCode Zen/Go, Meta through Muse Code).
> forget kilo, we will use the direct provider.

## 2026-12-09 | Models and keys
Rule: Ember fallback order. General: OpenCode, then OpenCode Go, then Meta direct. Running tasks: Meta's own provider first, then OpenCode (Zen, then Go).
> Also to note that you have fallback options for Ember at each level. So suppose open code you have put as the highest priority. If open code is not replying as unavailable, you use open code go, and if it is also unavailable, use meta direct. Understood? So there will be 3 levels. But for running tasks, I would flip the priority. For any running task on Ember, use the Meta's own provider as the first priority and then open code as the second priority.
