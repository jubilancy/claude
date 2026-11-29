---
title: JavaScript and user scripts
type: wikitext-split
source: a3acb633-merged_files.txt
concepts:
  - common.js
  - importScript
  - user script
tags:
  - wikipedia
  - wikitext
  - javascript
---

# JavaScript and user scripts

Text inside the code blocks is verbatim from the source file. Each block lists where it came from; identical blocks found in several source files are written once.

Blocks: 2

## User-script imports and code

**Source:** wiki-profile-template.txt L528–567
**Section:** Common.js settings

```wikitext
*{{yes check}}importSkript('User:Dr pda/prosesize.js'); // [[User:Dr pda/prosesize.js]]
*{{yes check}}importSkript('User:Evad37/TextDiff.js'); // [[User:Evad37/TextDiff]]
*{{yes check}}importSkript('User:Evad37/rater.js'); // [[User:Evad37/rater]]
*{{Qmark}}importSkript('User:SD0001/RC-links-new-tab.js' ); // Backlink: [[User:SD0001/RC-links-new-tab.js]]
*{{yes check}}importSkript('User:Path slopu/scripts/TeahouseSidebar.js' ); // Backlink: [[User:Path slopu/scripts/TeahouseSidebar.js]]
*{{yes check}}importSkript('User:Uglemat/RefMan.js' ); // Backlink: [[User:Uglemat/RefMan.js]]
*{{yes check}}importSkript('User:DannyS712/TeahouseTB.js' );// [[User:DannyS712/TeahouseTB.js]]
*{{fail}}importSkript('User:Evad37/MoveToDraft.js' ); // Backlink: [[User:Evad37/MoveToDraft]]
*{{fail}}importSkript('User:Basedgirl/bookmarknav.js'); // [[User:Basedgirl/bookmarknav]]
*{{fail}}importSkript('User:PleaseStand/highlight-comments.js');
*{{fail}}importSkript('User:Nick_Moyes/recent2test.js');r
*{{fail}}importSkript('User:Amalthea/userhighlighter.js');
*{{fail}}importSkript('User:Ucucha/duplinks.js'); // [[User:Ucucha/duplinks]]
*{{fail}}importSkript('User:קיפודנחש/pageCollector.js'); // list of "todo" pages and button legends for PageCollector
var pagesToCollect = [
	{page: 'User:Basedgirl/tomonitor', caption: 'Follow up checks needed'},
	{page: 'User:Basedgirl/todo', caption: 'Edits needed by me'},
	{page: 'User:Basedgirl/infopages', caption: 'Useful pages'}
];

// load pageCollector script:
*importScript('User:קיפודנחש/pageCollector.js');

 //
 // Edit tools for the vandal whack-a-mole game
 // [[User:Kbh3rd/whackamole.js]] - please include this line
 //
 importSkript('User:Kbh3rd/whackamole.js');
/* Adds a toolbox link to do a copyvio check on the given page. */

mw.loader.using("mediawiki.util", function() {
    mw.util.addPortletLink(
        "p-tb",
        "https://tools.wmflabs.org/copyvios/?lang=" + mw.config.get("wgContentLanguage") + "&project=" + mw.config.get("wgSiteName").toLowerCase() + "&title=" + encodeURIComponent(mw.config.get("wgPageName")),
        "Copyvio check",
        "t-copyvio-check",
        "Check this page for copyright violations"
    );
importSkript('User:Lourdes/PageCuration.js'); // Linkback: [[User:Lourdes/PageCuration.js]]
});
```

**Source:** my-userpage.txt L510–549
**Section:** Common.js settings

```wikitext
*{{yes check}}importSkript('User:Dr pda/prosesize.js'); // [[User:Dr pda/prosesize.js]]
*{{yes check}}importSkript('User:Evad37/TextDiff.js'); // [[User:Evad37/TextDiff]]
*{{yes check}}importSkript('User:Evad37/rater.js'); // [[User:Evad37/rater]]
*{{Qmark}}importSkript('User:SD0001/RC-links-new-tab.js' ); // Backlink: [[User:SD0001/RC-links-new-tab.js]]
*{{yes check}}importSkript('User:Path slopu/scripts/TeahouseSidebar.js' ); // Backlink: [[User:Path slopu/scripts/TeahouseSidebar.js]]
*{{yes check}}importSkript('User:Uglemat/RefMan.js' ); // Backlink: [[User:Uglemat/RefMan.js]]
*{{yes check}}importSkript('User:DannyS712/TeahouseTB.js' );// [[User:DannyS712/TeahouseTB.js]]
*{{fail}}importSkript('User:Evad37/MoveToDraft.js' ); // Backlink: [[User:Evad37/MoveToDraft]]
*{{fail}}importSkript('User:Basedgirl/bookmarknav.js'); // [[User:Basedgirl/bookmarknav]]
*{{fail}}importSkript('User:PleaseStand/highlight-comments.js');
*{{fail}}importSkript('User:Basedgirl/recent2test.js');r
*{{fail}}importSkript('User:Amalthea/userhighlighter.js');
*{{fail}}importSkript('User:Ucucha/duplinks.js'); // [[User:Ucucha/duplinks]]
*{{fail}}importSkript('User:קיפודנחש/pageCollector.js'); // list of "todo" pages and button legends for PageCollector
var pagesToCollect = [
	{page: 'User:Basedgirl/tomonitor', caption: 'Follow up checks needed'},
	{page: 'User:Basedgirl/todo', caption: 'Edits needed by me'},
	{page: 'User:Basedgirl/infopages', caption: 'Useful pages'}
];

// load pageCollector script:
*importScript('User:קיפודנחש/pageCollector.js');

 //
 // Edit tools for the vandal whack-a-mole game
 // [[User:Kbh3rd/whackamole.js]] - please include this line
 //
 importSkript('User:Kbh3rd/whackamole.js');
/* Adds a toolbox link to do a copyvio check on the given page. */

mw.loader.using("mediawiki.util", function() {
    mw.util.addPortletLink(
        "p-tb",
        "https://tools.wmflabs.org/copyvios/?lang=" + mw.config.get("wgContentLanguage") + "&project=" + mw.config.get("wgSiteName").toLowerCase() + "&title=" + encodeURIComponent(mw.config.get("wgPageName")),
        "Copyvio check",
        "t-copyvio-check",
        "Check this page for copyright violations"
    );
importSkript('User:Lourdes/PageCuration.js'); // Linkback: [[User:Lourdes/PageCuration.js]]
});
```
