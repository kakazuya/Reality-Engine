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

## 2026-12-09 | Week objective (interview rounds 1 and 2, about 12:00 IST)
Rule: see `tasks/OBJECTIVE.md` and the FRAMEWORK "9 Dec 2026 amendments". Recursive improvement; >=1 strategy beating each of the five indices on 2021-2025 and blind 2026; full audited rebuild in silos with least SSD wear; use 12-08 data; no trial cap with post-mortems; any dated public source in scope; ask Shivam only for extra paid models or deleting >50 GB unbacked critical data (>5 h rebuild); PC RAM 5 GB and no big builds on its SSD; Drive HTML hourly and a daily 21:00 summary thread; checker chain Ember > Sonnet high > agy SV Hydrogen high > agy Neo Hydrogen high > Opus medium > Neon high.
> 1. ... So my destination is to kind of use recursive improvement where any strategy that is looking promising, we keep on testing variants, adding data points, removing data points, doing some permutation combinations so that it becomes even more optimized and efficient across the time scales. And the goal that I gave you to keep hold of cache also was not a hard and fast rule. So you need to understand that holding cache instead of stocks was a general rule so that in every bear turn we don't lose money unnecessarily when we can know that the market is going to fall further. Nothing is hard and fast here. It is all a rule book, which are not physics rules. So there are exceptions at each level. For 6 days, I kind of agree to at least make one promotable strategy that is surviving the time scale from 2021 to 2025. And then it is running blind on the 2026 year and then surviving it as well. This is the least basic goal. Like, I would want you to actually achieve this. Otherwise, this whole project is like busted.
> 2. ... rebuild scope and order should be sort of as exhaustive as we can do so that the first future database that we are building is not either missing labels, gaps, corrupt data, unknowable data, or any sort of data that is not bound to any raw source and cannot be traced. So every data will have its own audit trail. How is it calculated? What was the process? Why the data is here? Who calculated it? Which model was that? What was the date? ... I would want you to fix all the gaps, whether be it critical or high, or medium or low problems in the database. But I would want it to in such a way that the SSD write can be done as little as possible so that the wear happens minimal. ... I am giving you full authority here. ... Perhaps try making some parallel database in silos, like 1, 2, or 3 at max in parallel, and then test for the problems on them again.
> 3. I would like to test the strategy on the latest database, obviously. ... Delete the database that was corrupt and in its place make the correct and quality wise best. ... Just select 12.8 and move on. Anyway, that 2026 whole year is just blind. So we will be testing or back testing on 2021 to 2025 and running blindly on 2026 financial year.
> 4. See, it is not that 8% drawdown is the hard and fast rule, but I would like to keep the drawdown to minimal whenever possible. ... Here your question is the which strategy we can make that is best and sustainable profit making. That is beating the benchmark. If the benchmark is not being beaten, there is no strategy. ... So here the goal is not to keep the drawdown to minimal. Here the goal is to make the profit as much as possible, and keeping the drawdown to minimal is a part of that ... As Warren Buffett said, never lose money as the first rule and don't forget the first rule. So it was based on that quote, not per se a mathematical boundary for you.
> 5. ... even if you are not able to find even one strategy that is surviving the benchmark comparison, it looks that there is a flaw in our approach rather than the trial itself. So figure out after each trial what went wrong, why was the strategy not performing, where did our own projection fell short, what happened in the market versus what we predicted. ... create your own recursive improvement loop here ... which data point supported the trials, which data point were against the trials, and how can we improve in the next ongoing trial. ... test the other parameters as well. First in isolation, then in combination, and then in combination and permutations. So I don't want to be having a cap on the trials, but I would want to analyze the trials and their results more thoroughly. So we know our mistakes and we know our strengths as well. Plus know how and know why.
> 6. ... I don't want to keep a cap on any scope. Use any available public information, either on the filing or on the news or any government release like PIB release, RBI release, some government policy releases that are coming on in the form of posts on X and then on their own websites, NSDL data, FPI data. I don't care how are we getting the data. I want the edge to be coming. ... the edge comes from knowing which companies are going to do well in future on their financial performance. ... whether a company is gonna create a revenue growth or not going 6 months to 2 years down the line, or if the profit is gonna increase or not. ... We have to create our whole strategy on this anchor only ... and then using this, we try to allocate the capital on those winning stocks and then see how can we minimize risk again while keeping the winning horses in line.
> 7. Ask me right now. I am here available. ... keep a note of all your questions ready whenever I am back at the desk. And you can shoot your questions with the skill wayfinder and I will answer them. ... Ideally, I would like you to understand my intent behind the project and act based on that. ... It's like my being my assistant, not the other way around.
> 8. ... just keep me hooked up only for either if you are spending money on paid models or you are deleting any store that is larger than 50 GB and holds critical data which is not backed up yet. ... If it is backed up on Google Drive, then I don't care, you can delete it. ... more than 5 hours to rebuild it, then that is your cutoff to ask me before deleting any data or using any paid model apart from the permissions I have already given you, which is like Gemini 4 hydrogen at high settings, Gemini 4 neon at high settings when even Opus 5.5 medium or Sonnet 5.5 high fails to loop in the resolution, and that's it. Any change in framework if you want to do, I don't have any reservations against that unless it is just an unproven marginal gain
> 9. ... Don't necessarily rebuild large database on the SSD because it is already wired up by 91% compared to laptop ... you can use graphics card, RAM, or CPU from the PC, or you can use storage as well, unless you are doing heavy writes on it. ... cap the RAM to maybe let's say 5 GB. ... Graphics cards, RAM, VRAM, I mean to say, you can use fully
> 10. ... I would want to have my own copy available ... in the Google Drive as HTML file. ... update it every hour ... the daily summary of at 9 p.m. is fine. Not necessarily this thread, but yeah, you can post the summary with the summary name containing the thread. So let's say if the thread is there with name summary for the project of date 9th December 2026.
> 11. ... Muse will build. Another Muse Ember session will check. If the check fails, or if the check is too lenient, it will go to Sonnet 5.5 high. Or alternatively, if the Sonnet 5.5 usage is low, then give it to anti-gravity SV Gemini 4 hydrogen high. And if its usage is also used up, then give it to anti-gravity Neo Gemini 4 hydrogen high. And then even if it is not resolved in the checker process, then it give it to Gemini 4 Neon at high. ... Between Gemini 4 hydrogen high and Gemini 4 neon high, Opus 5.5 medium will sit.
> 12. The pace for which the building process should go is as fast as it can be, especially on the laptop. ... use its capacity to the fullest. ... if the whole machine is running at 100% or near to 100%, then offload some tasks to PC. You can use its CPU and GPU to its fullest as well. RAM use only 5 GB ... I am expecting the computer to run for the next 4 or 5 years, and similarly, for each day you will have to find out what is the right limit we can safely write ... For laptop, there is no such limit. ... don't unnecessarily start rewriting stuff just for the sake of it.
> Round 2: good for R1, R2, R3, R4, R5, R6, R7, R9, R10, R11, R12. For R8 I do think that X posts also give you metadata about the time of the post, you can use other sources as well like RSS feeds and many more, i just gave you examples.
> Start building now, further questions I will review later

## 2026-12-09 | Week objective (answers to orchestrator questions, afternoon)
Rule: `tasks/OBJECTIVE.md` sections 7-8: pre-tax index comparison; 2% of daily volume is a default the engine may break on decisive information by its own statistical criterion; Sensex drawdown limit; BH per family plus blind 2026 and 2019-2020; history back to 2010 allowed; final queried store at most 300 GB; economy ontology is the edge.
> 1: cool, looks good to me
> 2: if the info we have hit looks promising enough to break the rule then I am good on buying all at once too, Let's say, for example, we have some stock information available through either a policy change or a pivot in the company or a new order hitting. That would make the position of the company strong for the next 6 months to 2 years, just like what happened to pharma stocks during COVID, specifically the API manufacturing companies like Divi's Labs, Laurus Labs. So, any trigger that is worth breaking the rule can be used. So, the 2% rule is good in general, but it is not a hard stop. If the information that we have consumed looks promising enough to buy all at once at the current price, we will not hesitate. How to set the criteria that the information is decisive enough to break the rule? That's up to you. You can use mathematical models or some statistics to arrive at a conclusion when a 2% rule is good for a stopgap and when it is good to break it and buy all at in.
> 3: ok
> 4: how do you need the login, tell me
> 5: Looks good enough to me. Also, if you want, you can go and fetch earlier data as well if 5 years is not enough. I think we already hold prices from 2010 to 2026. Perhaps you can go and fetch some old annual reports, quarterly financial data, insider trading data, NSDL data, what else? Price volume delivery data, and old RSS feeds to complete the picture somewhat and test it. If you feel that 5 years is not enough, even after this recommendation of breaking the tests into various points of their own, I'm fine with it. As long as the database where we are creating final, like the combined storage of database should not exceed more than let's say 300 GB, because when we start querying the database after making it, it will become harder to query this large database. So I would like to keep it as minimum, but during training and backtesting, it is fine to make it larger as well, and focus on the ontology of the sectors, companies, supply demand, logistics, and how they interact with each other. That is where the real edge will come for us to understand how everything works in the economy. So technically what we are aiming at here is a communism style economy with all things accounted for. Soviet Union failed because it was not able to properly account what things needed to be produced and why and by how much. They were just random guesses. We are trying to aim for exact demand and supply computations, and if we achieve it, we will break capitalism in our own way.

## 2026-12-09 | Models and keys
Rule: New threads start on Claude (Sonnet 5.5 high) until 11 Dec 23:30 IST unless Claude's 5-hour quota is below 10%; `harness_quota` key `new_thread`.
> start new lineage threads on claude only going forward till 11 Dec 11:30 PM IST unless it's 5 hourly quota is below 10%, I have 68% weekly quota left waiting to be reset

## 2026-12-09 | Data and machines
Rule: Laptop `agavaibh` SSD: assume 300 TBW; no daily write cap while its wear reading (CrystalDiskInfo, NVMe Percentage Used) stays below 1% (health 100%); when health drops to 99% Shivam decides the next cap. Meanwhile, or with no reading in 8 days, 192 GB/day = (300 - 1.56 TB) / (365 x 5 x 0.85). smartctl uninstalled (blocked by the Intel RST VMD driver). Check: `ops_gate` ssd_budget.
> tell me what is the laptop's ssd health percent currently and then calculate how much write it allows if we assume the lifespan of laptop's ssd to be 5 years running on 85% of the year so 365*5*0.85 span. I will decide then
> uninstall it then
> let's assume 300 TB since crystaldiskinfo is telling 100%, no cap till the health drops to 99% of usage, then we will decide

## 2026-12-10 | Models and keys
Rule: Orchestrators run on paid lanes by quota budget (Claude Sonnet high, Antigravity SV and Neo Hydrogen high, Antigravity Neo Claude Sonnet high), never dying mid-session; no Muse Ember orchestration for the next 24 hours; OpenCode only free Muse Ember unless both Ember lanes are exhausted.
> It's already 3:02 am IST, I think it makes sense now to not delegate every task to one model because the 5 hourly quota is limiting us to use it to the full extent. So you'll have to, before launching any thread, take into account how much 5 hourly quota and weekly quota is left across anti-gravity SV, anti-gravity Neo, and Claude, and then decide which thread gets which model as orchestrator ... I would not want to waste any weekly quota and neither the 5 hourly quota on any harness and model combination except opencode ... no paid models are going to run through open code unless we ran out of quota on Muse Ember 1.1 also, both on open code and open code Go.
> For the next 24 hours, don't give orchestration to Ember. Uh, let the plan include anti-gravity Neo Claude quota as well, because it has also some Claude quota given, which you can use on Sonnet 5.5 high. It will be not much, but it may cover one session fully. ... Till that point, use only Claude, Anti-Gravity SV, Neo for orchestration. Rest of your plan looks good to me

## 2026-12-10 | Data and machines
Rule: Use the 200 Colab compute units (Antigravity Neo account, reset 13 Dec) for (1) GPU forecaster, attribution and placebo runs and (2) 2010-2020 annual report text and OCR; `tasks/OBJECTIVE.md` section 9.
> I have 200 compute units present in anti-gravity neo subscription in Colab, Google AI Colab. ... that will reset on 13th of December. So we have like 3 days. I want you to tell me how can we utilize those compute units regarding this project to maximize our value extraction from those compute units and benefiting the project in any way, shape or form we can do.
> go for both

## 2026-12-10 | Models and keys
Rule: OpenCode Go before Zen in both Muse Ember orders (tasks Meta > Go > Zen; else Go > Zen > Meta): Zen's free tier capped out twice on 10 Dec, Go never.
> agreed (to: put Go first in both Ember orders. For running tasks that would be Meta (Muse Code), then Go, then Zen.)

## 2026-12-10 | Goal and scope
Rule: The strategy's worst drawdown is compared with the indices that resemble the book (the shallower of Nifty Midcap 150 and Nifty Smallcap 250), not the Sensex. Decided after the v2 trials were seen, so the blind 2026 run stays decisive and the Sensex comparison is still reported.
> compare with midcap and smallcap

## 2026-12-10 | Goal and scope
Rule: W7 economy ontology's purpose is fast event spotting: when a policy change, world event or black swan arrives, the graph names which stocks should gain or lose, quantifies the effect and the gain over 6 months to 2 years. It is not meant to improve monthly stock picking, so it is tested as an event study, not as an add-on to the W2 forecaster. (Given after T-298 rounds 1-2 found no monthly edge over W2.)
> Gathering the supplier vendor ontology links will not directly help in picking up the stock, but when we get a news, let's say about a policy or a change in events of the world, we will have a knowledge graph or a ontology graph that will help us figure out quickly that which stocks are supposed to gain from this policy change and perhaps quantify it and then calculate the gains over 6 months to 2 years. So it is like a very quick initial spotting of the opportunities in the stocks based on the change of events happening in the world through policy changes or sudden erratic, uncertain black swan type of events.

## 2026-12-10 | Models and keys
Rule: Until 15 Dec all worker, reader, grader and vision work runs on free Muse Ember 1.1; no other model without asking. The ladder resumes 16 Dec.
> We are using Muse Ember 1.1 free till 15th ... I think the documents are not updated.

## 2026-12-10 | How we work
Rule: One home per fact (10 Dec): each rule, model pick, design and plan lives in one file; others link, never copy.
> Proposal (agreed design, brief T-316): One home per fact: each rule, model pick, design or plan lives in one file; others link, never copy.

## 2026-12-10 | How we work
Rule: Retiring a rule (10 Dec): row in `docs/rulings/RETIRED.md` (wording/date/reason/replaced-by/scope); `doc_gate` refuses retired wording stated as current in live docs.
> attach a date and reason as well so we know the context

## 2026-12-10 | How we work
Rule: Code model choice (10 Dec): scripts take worker/reader models from `harness_quota` chains, not own defaults.
> Proposal (agreed design, brief T-316): Code takes its model choice from one place (`harness_quota` chains), not its own defaults.

## 2026-12-10 | How we work
Rule: Weekly Ember clean-up (10 Dec): `stale_sweep.py` proposes closing moot tickets/archiving stale plans/designs; Shivam approves ('ok'); it changes nothing.
> Proposal: Weekly Ember clean-up proposes closing finished/moot tickets and archiving stale plans and designs; Shivam approves the list ("ok").
> ok

## 2026-12-10 | How we work
Rule: Caps stay (10 Dec): RULINGS 8,000, STATE 4,000 chars; shorten by moving history out, never dropping who/what a line covers.
> Proposal: Caps stay (RULINGS 8,000, STATE 4,000); shorten a line by moving history out, never by dropping who or what it covers ("ok").
> ok

## 2026-12-10 | Models and keys
Rule: AR atoms (T-313, 10 Dec): Colab first, Ember once units run out.
> Context: T-313 AR atom extraction page budget (80% page delivery ~350 Colab units at Qwen3-32B rates, ~120 left).
> you can use muse ember 1.1 if colab compute units are used up

## 2026-12-10 | Models and keys
Rule: AR atoms (T-313, 10 Dec): Ember is the main reader; Colab A100 only supplements, never holds reading (replaces 'Colab first, Ember once units run out').
> Context: A100/L4/G4 unavailable on Colab; Claude said extraction waits for a free A100.
> you can do the extraction on muse ember 1.1 as well, A100 was always meant to be supplementary and not a substitute for reading

## 2026-12-10 | Goal and scope
Rule: Blind periods held back: 2010-15 and H1 2027; no outcome computed over them; one look per locked version after it passes 2016-20 + 2021-23 + 2024-25 (`docs/research/FACTOR_LOOP.md` multi-regime rule 7).
> Context: Claude asked whether a fresh blind period should be held back (for example 2010-15, or the first half of 2027) before any further 2026 look, since 2026 has been seen three times.
> yeah, held it back

## 2026-12-10 | Models and keys
Rule: never OpenCode Zen; Ember runs on OpenCode Go (tasks Meta>Go, else Go>Meta). Replaces 'Meta>Go>Zen, else Go>Zen>Meta'.
> Context: Zen free-limit refusals found from the deck reader, daily summary and backtest jobs (10 Dec ~22:45 IST).
> madarchod terko opencode zen use krne kisne bola, jab opencode go ke through wo already available hai. Din se 75 baar smjha chuka samajh nhi aa rhi hai gaand k andhe

## 2026-12-11 | Data and machines
Rule: archive old build folders (tg_build 53.8 GB, t242, pilots) to Google Drive, verify, then delete them from the laptop; adopt a retention rule (current + previous snapshot only; raw copies and stage files deleted once a build passes its checks).
> Context: laptop C: filled; audit D:/RealityEngine/reports/2026-12-10_disk_usage.md.
> good to go, also let me know the SSD health
