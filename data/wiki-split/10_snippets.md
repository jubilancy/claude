---
title: Wikitext snippets
type: wikitext-split
source: a3acb633-merged_files.txt
concepts:
  - nowiki
  - code example
  - how-to
tags:
  - wikipedia
  - wikitext
  - snippets
---

# Wikitext snippets

Text inside the code blocks is verbatim from the source file. Each block lists where it came from; identical blocks found in several source files are written once.

Blocks: 10

## Wikitext snippets

**Source:** wiki-profile-template.txt L262–263 | also in: my-userpage.txt L247–248
**Section:** Helping other editors

```wikitext
*[[WP:Welcoming committee/Welcome templates|Selection of Welcome Templates]] No Pics: <nowiki>{{subst:W-cust}}; </nowiki> Tea Pic:<nowiki>{{subst:Welcome-t}}</nowiki> Lots of Links: <nowiki>{{subst:Welcomemenu}}</nowiki>
*Teahouse invite: <nowiki>{{subst:Wikipedia:Teahouse/Invitation|sign=~~~~}}</nowiki>
```

**Source:** wiki-profile-template.txt L444–461 | also in: my-userpage.txt L427–444
**Section:** Text blocks

```wikitext
*To add a 'submit for review' button to a draft article <code><nowiki>{{subst:AfC submission/draft}}</nowiki></code>.
*To add '''Project Assessment Template''' to Talk Page add the code <code><nowiki>{{WikiProject Plants|class=stub|importance=low|needs-image=yes}}</nowiki></code>.
*To convert sandbox article to '''Draft AfC''' [[WP:AfC]]: add the code <code><nowiki>{{subst:submit}}</nowiki></code> to top of the draft/sandbox page.
*To mark a userpage as a '''Userpage draft''': add the code  <code><nowiki>{{user page|logo=yes|noindex=yes}}</nowiki></code>
*To request '''Userpage delete''': Put the code <code><nowiki>{{db-user}}</nowiki></code> at top of the page, and save; an [[WP:administrator|administrator]] will delete the page.
*Code for adding '''page number''' after calling a reference:  <code><nowiki><ref name=bookname />{{rp|199}}</nowiki></code>
*To '''request an image''' of a botanist in an article, insert the code <code><nowiki>{{Image requested|date=October 2015|botanists}}</nowiki></code> in the talk page, which adds the article to Category:Wikipedia requested photographs of botanists.
*To insert '''the standard author abbreviation''', add the code <code><nowiki>{{botanist|J.Bloggs}}</nowiki></code>
*To insert '''citation needed''' template with reasons/date add the code <code><nowiki>{{citation needed|reason=Your explanation here|date=October 2015}}</nowiki></code>
*To flag a page containing '''no references''', add the code: <code><nowiki>{{Unr}}</nowiki></code>. See [[Template:Unreferenced]]
*To meet minimum critieria for articles on '''authors of plant species names''', add  <code><nowiki>{{Infobox scientist}}</nowiki></code>. See [[Template:Infobox_scientist]] for full details.
*To add reference '''listing all taxa'''' named by that botanist, add the text: <code>Bloggs has published over xxx scientific papers, and is the [[[Binomial_nomenclature#Authority|scientific authority]]] for over ??? plant taxa, predominantly in the [[Orchidaceae]]</code> ref: "Plant Names Search". The International Plant Names Index. Retrieved DD Month Year
*To insert a '''quotation''' <code><nowiki>{{Quote|text=quote goes here|author=K.Harold 1066}}</nowiki></code>
*To link to a '''foreign language wiki page''', with no English equivalent: <code><nowiki>{{illm|Achillea nana|fr|Achillée naine}}</nowiki></code>  This creates a red link to en wiki, and a small link to the live, foreign language page.
* To add WikiProject '''Alps banner''' (without gradings) use this code: <code><nowiki>{{WikiProject Mountains|class=|importance=|alps=yes|alps-importance=}}</nowiki></code>
*To put '''foreign language spelling''' of an article into introductory sentence: <code><nowiki>The '''Argentière Hut''' ([[French language|French]]: ''Refuge d'Argentière'') is a...  </nowiki></code>
*To convert '''metres to feet'''<code><nowiki>{{convert|4000|m|ft|0}}</nowiki></code> or <code><nowiki>{{convert|46|km|mi}</nowiki></code> or <code><nowiki>{{convert|20|km|mi|0|abbr=on}}</nowiki></code>
*Adding '''reference section''' with good column layout: <code><nowiki>==References=={{Reflist|30em}}</nowiki></code>
```

**Source:** wiki-profile-template.txt L464–477
**Section:** Text blocks

```wikitext
*'''DYK assessment''':<code><nowiki>:* 
:* The article is a 5-fold expansion in last7 days: {{ok}}
:* The article is long enough: {{ok}}
:* The hook is interesting: {{ok}}
:* The hook is referenced: {{ok}}
:* The hook is below 200 characters: {{ok}}
:* No (0%) copyvio found with Earwig's tool: {{ok}}
:* The article follows most other important policies: {{ok}}
:* QPQ: {{ok}}
:* [[File:Symbol confirmed.svg|16px]] Article is good to go. </nowiki></code>
*To '''bulk spellcheck using Google''' e.g.: find 'Portugese'<code><nowiki>"Portugese" -inurl:wiki/Template -inurl:wiki/File -inurl:wiki-User -intitle:Talk -inurl:wiki-Wikipedia -inurl:wiki-WP -"redirected-from" site:en.wikipedia.org</nowiki></code>
<code><nowiki></nowiki></code>
<code><nowiki></nowiki></code>
<code><nowiki></nowiki></code>
```

**Source:** my-userpage.txt L447–459
**Section:** Text blocks

```wikitext
*'''DYK assessment''':<code><nowiki>:* :* The article is a 5-fold expansion in last7 days: {{ok}}
:* The article is long enough: {{ok}}
:* The hook is interesting: {{ok}}
:* The hook is referenced: {{ok}}
:* The hook is below 200 characters: {{ok}}
:* No (0%) copyvio found with Earwig's tool: {{ok}}
:* The article follows most other important policies: {{ok}}
:* QPQ: {{ok}}
:* [[File:Symbol confirmed.svg|16px]] Article is good to go. </nowiki></code>
*To '''bulk spellcheck using Google''' e.g.: find 'Portugese'<code><nowiki>"Portugese" -inurl:wiki/Template -inurl:wiki/File -inurl:wiki-User -intitle:Talk -inurl:wiki-Wikipedia -inurl:wiki-WP -"redirected-from" site:en.wikipedia.org</nowiki></code>
<code><nowiki></nowiki></code>
<code><nowiki></nowiki></code>
<code><nowiki></nowiki></code>
```

**Source:** wiki-profile-syntax.txt L84–85
**Section:** Move

```wikitext
On talk page:{{nbsp|2}}<code><nowiki>{{subst:WP:RMtalk|</nowiki>''CurrentTitle''|''ProposedTitle''|''Rationale''}}</code> <!--{{subst:TPSRM|ProposedTitle|Rationale}})--><br/>
On [[Wikipedia:Requested moves#Current proposals|WP:RM]]:{{nbsp|2}}<code><nowiki>{{subst:WP:RM|</nowiki>''CurrentTitle''|''ProposedTitle''|''Rationale''}}</code><br/>
```

**Source:** wiki-profile-syntax.txt L92–93
**Section:** Move

```wikitext
On category page:{{nbsp|2}}<code><nowiki>{{subst:cfr|</nowiki>''newname''&nbsp;(|''CfD&nbsp;heading'')&nbsp;}}</code><br/>
On [[Wikipedia:Categories for discussion#Current discussions|WP:CfD]]:{{nbsp|2}}<code><nowiki>{{subst:cfr2|</nowiki>''oldname''|''newname''|text=''reason''}} <nowiki>~~~~</nowiki></code><br/>
```

**Source:** wiki-profile-syntax.txt L199–201
**Section:** Footnotes (WP:FN)

```wikitext
* For each footnote: <code><nowiki><ref>...</ref></nowiki></code> within text.
* To set up footnote for more than one use: <code><nowiki><ref name="</nowiki>''Name''">...</ref></code>, then <code><nowiki><ref name="</nowiki>''Name''"/></code> thereafter.
* To list footnotes: {{tl|reflist}} or <code><nowiki><div class="references-small"><references/></div></nowiki></code>
```

**Source:** wiki-profile-syntax.txt L204–205
**Section:** Option to hide material

```wikitext
<code>{{tlp|hidden begin|header&#61;[''Name indicating what's hidden'']...}}</code>
: {{smaller|(Example: <code><nowiki>{{hidden begin|title=''Name''|titlealign=left|bodyalign=left|titlebackground=#ffffff|bodybackground=#ffffff}}&nbsp;)</nowiki>}}
```

**Source:** wiki-profile-syntax.txt L207
**Section:** Option to hide material

```wikitext
<code>{{tl|hidden end}}</code>
```

**Source:** wiki-profile-syntax.txt L241
**Section:** Settings

```wikitext
; [[Special:Preferences|Raw signature]] : <code><nowiki>[[User:David Kernow|David Kernow]]&amp;nbsp;<span style="font-size:90%;">[[User talk:David Kernow|(talk)]]</span></nowiki></code>
```
