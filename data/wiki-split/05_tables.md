---
title: Tables
type: wikitext-split
source: a3acb633-merged_files.txt
concepts:
  - wikitable
  - barnstar
  - navigation bar
tags:
  - wikipedia
  - wikitext
  - tables
---

# Tables

Text inside the code blocks is verbatim from the source file. Each block lists where it came from; identical blocks found in several source files are written once.

Blocks: 7

## Other tables

**Source:** wiki-profile-template.txt L46–48 | also in: my-userpage.txt L34–36
**Section:** Notices

```wikitext
{|
|{{signpost-subscription}}
|}
```

**Source:** wiki-profile-syntax.txt L21–80

```wikitext
{| width="100%" style="background:transparent;"
|-
|width="80px" style="vertical-align:top;"|
'''Reference'''
|colspan="3"|
[[Wikipedia:Extended image syntax|Image syntax]]{{·}} 
[[Wikipedia:Image use policy|Image use policy]]{{·}} [http://meta.wikimedia.org/wiki/Help:Magic_words Magic words]{{·}} 
{{tl|Ctlf}}{{·}} 
[[Wikipedia:How to fix bunched-up edit links|Fix bunched-up &#91;edit&#93;s]]{{·}} 
[[/Internet sources re hyphens and adverbs|Hyphens and adverbs]]{{·}} 
[http://www.andreas.com/faq-char.html Special characters]{{·}} 
[[Wikipedia:Criteria for speedy deletion|Criteria for speedy deletion]]
<div style="width:100%; -moz-column-count:4; column-count:4; font-size:90%;">
<nowiki><small></nowiki> = 80% = 0.8em<br/>
<nowiki><big></nowiki> = 20% = 1.2em</br>
middot = Alt + 0183<br/>
bullet = Alt + 0149<br/>
para = Alt + 0182<br/>
[ = &amp;#91;{{nbsp|4}}] = &amp;#93;<br/>
colon = &amp;#58;<br/>
{ = &amp;#123;{{nbsp|4}}} = &amp;125;<br/>
micro = Alt + 0181<br/>
</div>
|- valign="top"
|
'''[[Wikipedia:Template messages|Templates]]'''
|colspan="3"|
[[/Links to templates|/Links]]{{·}} 
{{cat|Wikipedia templates}}{{·}} 
[[Wikipedia:Navigational templates|Navigational]]{{·}} [http://meta.wikimedia.org/wiki/ParserFunctions ParserFunctions]{{·}} 
[[Wikipedia:List of indefinitely protected pages|Indefinitely protected]]{{·}} 
[[:Category:Infobox templates|Infoboxes]]{{·}} [[:Category:Language icons|Language icons]]{{·}} [[Wikipedia:NavFrame|NavFrame]]&nbsp;{{smaller|(See also [[#Nav]] below)}}{{·}} 
<small>{{tl|archivebox}}</small> &rarr; {{tl|Archive box}}
<span style="font-size:90%;">{{nowrap|{{tl|Navigational templates}} <small>([[/Template:Navigational templates|/simpler version]])}}{{·}} 
[[/Template:Disambiguation and redirection templates|/]]{{tl|Disambiguation and redirection templates}}</span><br/>
{{hidden begin|title=/doc page header/footer|titlealign=left|bodyalign=left|titlebackground=lavender|bodybackground=}}
<pre>
<includeonly>{{template doc page transcluded}}</includeonly>
<noinclude>{{template doc page viewed directly}}</noinclude>
<!-- EDIT TEMPLATE DOCUMENTATION BELOW THIS LINE -->



{{/doc}}
<!--Please add any interwiki links etc on the /doc page, not here - thanks!-->
</noinclude>
</pre>
{{hidden end}}
|-
|
'''Requests'''
|width="40%"|
[[Wikipedia:Bot requests|for bot work]]{{·}} 
[[Wikipedia:Requests for comment/All|for comment]]{{·}} 
[[Wikipedia:Requests for expansion|for expansion]]
|width="60px"|
'''Search'''
|
[[Special:Prefixindex|Prefix index]]
|}
```

**Source:** wiki-profile-syntax.txt L105–122
**Section:** Styles, classes, divs

```wikitext
{| style="background:transparent;"
|width="85px"| '''Tables'''
| class="wikitable sortable"; see also {{tl|commas}}<br/>class= mergedtoprow, mergedrow, mergedbottomrow<br/>Example use of border[-''TRBL'']-style:hidden to remove cell: [[Yerevan#Geography and climate]]
|-
| '''Columns'''
| style= "(width=''X''%;) -moz-column-count:''N''; column-count:''N'';"> where N = 2, 3, ...
|-
| margin
| style="...margin:''top'' ''right'' ''bottom'' ''left'';..."
|-
|align="center"| independent float
|
<small><pre><div style="position:relative;">
...
<div style="position:absolute; top:0px; [right/left]:0px;">...''independent item''...</div>
...
</div></pre></small>
|}
```

**Source:** wiki-profile-syntax.txt L138–142
**Section:** Nav

```wikitext
{| class="toccolours" align="center" style="width:80%; text-align:center;"
| <div style="position:relative; width: 100%; background-color:#ccf;"><div style="position:absolute; left:0; top:0;">Left-aligned text</div>Centered inline text</div>
|-
| [[Lorem ipsum|Lorem ipsum dolor sit amet]]{{·}} [[The quick brown fox jumps over the lazy dog]]{{·}} [[asdf]]
|}
```

## Barnstars

**Source:** wiki-template_3.txt L30–57

```wikitext
{| style="border: 1px solid gray; background-color: #fdffe7;"
|rowspan="2" style="vertical-align:middle;" | [[File:Barnstar of Reversion Hires.png|100px]]
|rowspan="2" |
|style="font-size: x-large; padding: 0; vertical-align: middle; height: 1.1em;" | '''The Anti-Vandalism Barnstar'''
|-
|style="vertical-align: middle; border-top: 1px solid gray;" | Thanks for fighting vandalism. [[User:RicePro|RicePro]] ([[User talk:RicePro|talk]]) 15:07, 21 May 2018 (UTC)
|}
{| style="border: 1px solid gray; background-color: #fdffe7;"
|rowspan="2" style="vertical-align:middle;" | [[File:Barnstar of Reversion Hires.png|100px]]
|rowspan="2" |
|style="font-size: x-large; padding: 0; vertical-align: middle; height: 1.1em;" | '''The Anti-Vandalism Barnstar'''
|-
|style="vertical-align: middle; border-top: 1px solid gray;" | For keeping Lego-related articles clean. '''[[User:Teratix|<span style="color:#4b0082">Tera</span>]][[User talk:Teratix|<span style="color:#ff7b25">TIX</span>]]''' 01:18, 27 June 2018 (UTC)
|}<!--template:The Anti-Vandalism Barnstar-->
{| style="border: 1px solid gray; background-color: #fdffe7;"
|rowspan="2" style="vertical-align:middle;" | [[Image:Barnstar_of_Reversion2.png|100px]]
|rowspan="2" |
|style="font-size: x-large; padding: 0; vertical-align: middle; height: 1.1em;" | '''The Anti-Vandalism Barnstar'''
|-
|style="vertical-align: middle; border-top: 1px solid gray;" | You are doing a good job keeping this place clean. [[User:Shellwood|Shellwood]] ([[User talk:Shellwood|talk]]) 14:56, 5 July 2018 (UTC)
|}<!--template:The Anti-Vandalism Barnstar-->
{| style="border: 1px solid gray; background-color: #fdffe7;"
|rowspan="2" style="vertical-align:middle;" | {{#ifeq:alt|alt|[[File:Userpage Barnstar Hires.png|100px]]|[[File:Userpage barnstar.svg|100px]]}}
|rowspan="2" |
|style="font-size: x-large; padding: 0; vertical-align: middle; height: 1.1em;" | '''The Userpage Barnstar'''
|-
|style="vertical-align: middle; border-top: 1px solid gray;" | Great job putting all those templates on your userpage . It is one of the best User pages I have seen on Wikipedia. [[User:Kpgjhpjm|<span style="color: #77B5FE">Kpgj</span>]][[User talk:Kpgjhpjm|<span style="color: red">hpjm</span>]] 03:35, 14 July 2018 (UTC)
|}
```

## Page-view stats (Graph:PageViews)

**Source:** wiki-template_3.txt L199–243
**Section:** Other stuff

```wikitext
{|align="left"
|{{center|{{Graph:PageViews|90|User:Abelmoschus Esculentus|color=#3d4e5f}}}}
|-
|{{center|{{Clickable button 2|refresh|url={{fullurl:User:Abelmoschus Esculentus}}?action=purge}}}}
|}
{|align="right"
|{{center|{{Graph:PageViews|90|User talk:Abelmoschus Esculentus|color=#3d4e5f}}}}
|-
|{{center|{{Clickable button 2|refresh|url={{fullurl:User:Abelmoschus Esculentus}}?action=purge}}}}
|}
{|align="left"
|{{center|{{Graph:PageViews|90|User:Abelmoschus Esculentus/Thoughts about Wikipedia|color=#3d4e5f}}}}
|-
|{{center|{{Clickable button 2|refresh|url={{fullurl:User:Abelmoschus Esculentus}}?action=purge}}}}
|}
{|align="right"
|{{center|{{Graph:PageViews|90|User:Abelmoschus Esculentus/Color list|color=#3d4e5f}}}}
|-
|{{center|{{Clickable button 2|refresh|url={{fullurl:User:Abelmoschus Esculentus}}?action=purge}}}}
|}
{|align="left"
|{{center|{{Graph:PageViews|90|User:Abelmoschus Esculentus/To-do|color=#3d4e5f}}}}
|-
|{{center|{{Clickable button 2|refresh|url={{fullurl:User:Abelmoschus Esculentus}}?action=purge}}}}
|}
{|align="right"
|{{center|{{Graph:PageViews|90|User:Abelmoschus Esculentus/Wikitext Cheatsheet|color=#3d4e5f}}}}
|-
|{{center|{{Clickable button 2|refresh|url={{fullurl:User:Abelmoschus Esculentus}}?action=purge}}}}
|}
{|align="left"
|{{center|{{Graph:PageViews|90|User:Abelmoschus Esculentus/Userboxes‎|color=#3d4e5f}}}}
|-
|{{center|{{Clickable button 2|refresh|url={{fullurl:User:Abelmoschus Esculentus}}?action=purge}}}}
|}
{|align="right"
|{{center|{{Graph:PageViews|90|User:Abelmoschus Esculentus/Userboxes/Experienced editor no admin (male)‎|color=#3d4e5f}}}}
|-
|{{center|{{Clickable button 2|refresh|url={{fullurl:User:Abelmoschus Esculentus}}?action=purge}}}}
|}
{|align="left"
|{{center|{{Graph:PageViews|90|User:Abelmoschus Esculentus/Userboxes/Experienced editor no admin (female)‎|color=#3d4e5f}}}}
|-
|{{center|{{Clickable button 2|refresh|url={{fullurl:User:Abelmoschus Esculentus}}?action=purge}}}}
|}
```

## Navigation bars with icons

**Source:** wiki-profile-template_2.txt L10–28

```wikitext
{| width=100% align=center style= "text-align:center;background:#7FFFD4;border-radius:15px;"
|- colspan=10 style= "text-align:center;background:#0000FF;color:white;border-radius:15px;"
| colspan=18 |'''''Me'''''
|-
| width="5%" | [[File:Crystal knetconfig.png|40x40px|link=User:Basedgirl|User:Basedgirl]]
| width="9%" | '''''[[User:Basedgirl|Home]]'''''
| width="5%" | [[File:Crystal kdmconfig.png|40x40px|link=User talk:Basedgirl|User talk:Basedgirl]]
| width="9%" | '''''[[User talk:Basedgirl|Talk]]'''''
| width="5%" | [[File:Crystal keditbookmarks.png|40x40px|link=User:Basedgirl/Awards|User:Basedgirl/Awards]]
| width="9%" | '''''[[User:Basedgirl/Awards|Awards]]'''''
| width="5%" | [[File:Crystal kbackgammon engine.svg|40x40px|link=User:Basedgirl/Sandbox|User:Basedgirl/Sandbox]]
| width="9%" | '''''[[User:Basedgirl/Sandbox|Sandbox]]'''''
| width="5%" | [[File:Crystal_Clear_app_antivirus.png|40x40px|link=Wikipedia:Tools/Optimum tool set|Wikipedia:Tools/Optimum tool set]]
| width="9%" | '''''[[Wikipedia:Tools/Optimum tool set|Toolbox]]'''''
| width="5%" | [[File:Crystal kfm.png|40x40px|link=User:Basedgirl/Workshop|User:Basedgirl/Workshop]]
| width="9%" | '''''[[User:Basedgirl/Workshop|Subpages]]'''''
|-
| 
|}
```
