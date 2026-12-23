# License quote — NOAA GHCN-Daily

Status: **EVIDENCE CAPTURED; OWNER APPROVAL PENDING.** Plan §2.3 rule 3 needs a verbatim excerpt
covering commercial redistribution, the source URL and fetch date, and a Wayback snapshot. Quotes D, E
and F below were added on 2026-12-23 after the lane P review said the first capture (A–C) did not meet
that rule. The added evidence has not been re-reviewed by lane P. Nothing here is approved: this source
must not serve public traffic until the owner approves it.

## The statement that covers use without restriction

### D. NOAA Open Data Dissemination (NODD) registry entry for GHCN-Daily — License

> NOAA data disseminated through NODD is made available under the Creative Commons 1.0 Universal Public Domain Dedication (CC0-1.0) license, which is well-known and internationally recognized. There are no restrictions on the use of the data. The data are open to the public and can be used as desired. NOAA has adopted the Creative Commons license to ensure maximum use of our data, to spur and encourage exploration and innovation throughout the industry. This license is applicable to each of the NOAA datasets made available by NODD. NOAA requests attribution for the use or dissemination of unaltered NOAA data. However, it is not permissible to state or imply endorsement by or affiliation with NOAA. If you modify NOAA data, you may not state or imply that it is original, unaltered NOAA data.

How to cite (same page):

> NOAA Global Historical Climatology Network Daily (GHCN-D) was accessed on DATE from https://registry.opendata.aws/noaa-ghcn.

Scope note (driver, inference, not a quote): D is the license for NOAA's GHCN-Daily data as disseminated
through NODD. This project fetches the same dataset from NCEI's Access API, not from the NODD bucket,
so D is read as NOAA's statement about the dataset. The owner decides whether that is enough.

### E. NCEI dataset record for GHCN-Daily (C00861) — Use and Access Constraints

> Use Constraints Cite as: Menne, Matthew J., Imke Durre, Bryant Korzeniewski, Shelley McNeill, Kristy Thomas, Xungang Yin, Steven Anthony, Ron Ray, Russell S. Vose, Byron E.Gleason, and Tamara G. Houston (2012): Global Historical Climatology Network - Daily (GHCN-Daily), Version 3. [indicate subset used]. NOAA National Climatic Data Center. doi:10.7289/V5D21VHZ [access date]. Publications citing this dataset should also cite the following article: Matthew J. Menne, Imke Durre, Russell S. Vose, Byron E. Gleason, and Tamara G. Houston, 2012: An Overview of the Global Historical Climatology Network-Daily Database. J. Atmos. Oceanic Technol., 29, 897-910. doi:10.1175/JTECH-D-11-00103.1. Use liability: NOAA and NCEI cannot provide any warranty as to the accuracy, reliability, or completeness of furnished data. Users assume responsibility to determine the usability of these data. The user is responsible for the results of any application of this data for other than its intended purpose.

> Access Constraints Distribution liability: NOAA and NCEI make no warranty, expressed or implied, regarding these data, nor does the fact of distribution constitute such a warranty. NOAA and NCEI cannot assume liability for any damages caused by any errors or omissions in these data. If appropriate, NCEI can only certify that the data it distributes are an authentic copy of the records that were accepted for inclusion in the NCEI archives. Fees In most cases, electronic downloads of the data are free.

Reading (driver): the NCEI record states citation and liability terms only. It puts no restriction on
the use of GHCN-Daily itself.

## Condition: United States stations only, for now

### F. NCEI Global Summary of the Day (GSOD) readme, lines 11–20 (WMO Resolution 40 notice)

> The data summaries provided here are based on data exchanged under the World 
> Meteorological Organization (WMO) World Weather Watch Program according to WMO 
> Resolution 40 (Cg-XII). This allows WMO member countries to place restrictions on the 
> use or re-export of their data  for commercial purposes outside of the receiving country.  
> Data for selected countries may, at times, not be available through this system.   
> 
> Those countries' data summaries and products which are available here are intended for
> free and unrestricted use in research, education, and other non-commercial activities.  
> However, for non-U.S. locations' data, the data or any derived product shall not be provided 
> to other users or be used for the re-export of commercial services.

The GHCN-Daily readme lists GSOD and its successor among its data sources (readme v3.35, lines 362–363):

>            2     = Synoptic Summary of the Day (SSOD) "version 2", the 
>                    successor to GSOD (source 'S')

Consequence (lane P review, 2026-12-23): some GHCN-Daily values come from sources whose own notice bars
passing non-U.S. data to other users or using it for commercial services. Until NCEI confirms otherwise in
writing, the product serves only U.S. stations (station IDs beginning `US`). The default station,
`USW00094728`, is a U.S. station.

## Earlier quotes (context)

### A. NOAA public-domain statement (NOAA Global Monitoring Laboratory disclaimer)

> The information on government servers are in the public domain, unless specifically annotated otherwise, and may be used freely by the public so long as you do not 1) claim it is your own (e.g. by claiming copyright for NOAA information – see next paragraph), 2) use it in a manner that implies an endorsement or affiliation with NOAA, or 3) modify it in content and then present it as official government material. You also cannot present information of your own in a way that makes it appear to be official government information.

> As required by 17 U.S.C. 403, third parties producing copyrighted works consisting predominantly of the material appearing in NOAA web pages must provide notice with such work(s) identifying the NOAA material incorporated and stating that such material is not subject to copyright protection.

> The user assumes the entire risk related to its use of the data and products. GML is providing this data "as is," and GML disclaims any and all warranties, whether express or implied, including (without limitation) any implied warranties of merchantability or fitness for a particular purpose. In no event will GML be liable to you or to any third party for any direct, indirect, incidental, consequential, special or exemplary damages or lost profit resulting from any use or misuse of this data.

### B. NCEI: how to cite GHCN-Daily (official dataset README, Version 3.35)

> How to cite:
> 
> Note that the GHCN-Daily dataset itself now has a DOI (Digital Object Identifier)
> so it may be relevant to cite both the methods/overview journal article as well
> as the specific version of the dataset used.
> 
> The journal article describing GHCN-Daily is:
> Menne, M.J., I. Durre, R.S. Vose, B.E. Gleason, and T.G. Houston, 2012:  An overview
> of the Global Historical Climatology Network-Daily Database.  Journal of Atmospheric
> and Oceanic Technology, 29, 897-910, doi:10.1175/JTECH-D-11-00103.1.
> 
> To acknowledge the specific version of the dataset used, please cite:
> Menne, M.J., I. Durre, B. Korzeniewski, S. McNeill, K. Thomas, X. Yin, S. Anthony, R. Ray,
> R.S. Vose, B.E.Gleason, and T.G. Houston, 2012: Global Historical Climatology Network -
> Daily (GHCN-Daily), Version 3. [indicate subset used following decimal,
> e.g. Version 3.12].
> NOAA National Climatic Data Center. http://doi.org/10.7289/V5D21VHZ [access date].

### C. National Weather Service variant (covers NWS Web pages only; supplementary)

> The information on National Weather Service (NWS) Web pages are in the public domain, unless specifically noted otherwise, and may be used without charge for any lawful purpose so long as you do not: 1) claim it is your own (e.g., by claiming copyright for NWS information -- see below), 2) use it in a manner that implies an endorsement or affiliation with NOAA/NWS, or 3) modify its content and then present it as official government material. You also cannot present information of your own in a way that makes it appear to be official government information.

## Source

| Quote | URL | Fetched (UTC) | HTTP | Wayback snapshot |
|---|---|---|---|---|
| A | https://www.gml.noaa.gov/about/disclaimer.html | 2026-12-23T16:52Z | 200 | not archived: two save attempts failed with HTTP 520 (see below) |
| B | https://www.ncei.noaa.gov/pub/data/ghcn/daily/readme.txt | 2026-12-23T16:49Z and 17:13Z | 200 | https://web.archive.org/web/20261223171608/https://www.ncei.noaa.gov/pub/data/ghcn/daily/readme.txt |
| C | https://www.weather.gov/disclaimer | 2026-12-23T16:52Z | 200 | https://web.archive.org/web/20261223171634/https://www.weather.gov/disclaimer |
| D | https://registry.opendata.aws/noaa-ghcn/ | 2026-12-23T17:13Z | 200 | https://web.archive.org/web/20261223171414/https://registry.opendata.aws/noaa-ghcn/ |
| E | https://www.ncei.noaa.gov/access/metadata/landing-page/bin/iso?id=gov.noaa.ncdc:C00861 | 2026-12-23T17:13Z | 200 | https://web.archive.org/web/20261223171524/https://www.ncei.noaa.gov/access/metadata/landing-page/bin/iso?id=gov.noaa.ncdc:C00861 |
| F | https://www.ncei.noaa.gov/data/global-summary-of-the-day/doc/readme.txt | 2026-12-23T17:13Z | 200 | https://web.archive.org/web/20261223171556/https://www.ncei.noaa.gov/data/global-summary-of-the-day/doc/readme.txt |

Every snapshot listed with a URL was opened again on 2026-12-23 and checked to contain the quoted text.

Other snapshot: https://web.archive.org/web/20261223171808/https://www.noaa.gov/information-technology/open-data-dissemination
(NOAA's NODD program page, archived 2026-12-23T17:18Z; it describes the program and carries no license text.)
An earlier save of https://www.noaa.gov/disclaimer (https://web.archive.org/web/20261223165108/https://www.noaa.gov/disclaimer)
is a page about external links and carries no data terms.

## Gap

- Quote A could not be archived: archive.org answered HTTP 520 on both attempts (16:55Z, 17:16Z).
- `www.noaa.gov` answered CloudFront "403 Request blocked" to this client, so no NOAA-wide page was read
  live; the archived NODD program page above is the only NOAA-wide page on record and has no license text.
- D is declared for the NODD dissemination; the project uses NCEI's Access API (see the scope note).
- Non-U.S. data: written confirmation has not been requested. Contacts named by the P review:
  ncdc.ghcnd@noaa.gov or nodd@noaa.gov. Sending that e-mail needs the owner's approval.
- Non-NOAA U.S. contributors (for example CoCoRaHS, RAWS): terms not checked (P review: low risk).

## Conditions for the product if the owner approves (from the lane P review)

- Serve U.S. stations only until non-U.S. use is confirmed in writing.
- Every page and every API response carries `"source"` (NCEI's "Cite as" text with DOI 10.7289/V5D21VHZ,
  dataset version and access date) and `"license"` (`CC0-1.0`).
- State "Not affiliated with or endorsed by NOAA or NCEI." Use no NOAA logo and no "NOAA" or "official"
  in the product name.
- Converted values are modified data: label them as derived, never as official; keep the source flags.
- Identify the GHCN-Daily material as not subject to copyright (17 U.S.C. 403); never claim the data.
- Give no warranty; never imply NCEI-certified data.
- Re-check these pages monthly and stop the source on any change (plan §2.3 rule 6).

## TODO

- [ ] Owner approves or rejects (decision covers quotes D–F and the U.S.-only scope).
- [ ] If asked for: owner approves sending the non-U.S. data question to NCEI/NODD.
- [ ] Add `"source"` and `"license"` to API responses and the attribution line to the pages (plan §2.3 rule 5).

## Who captured what

- 2026-12-23 16:49–16:56Z: quotes A–C and the first draft, U8 build worker (zai/glm-5.4).
- 2026-12-23 ~17:05Z: lane P review (anthropic/claude-opus-5-5, read-only): `needs_more_evidence`;
  verbatim copy in `ops/reviews/2026-12-23-license-p-review.md`.
- 2026-12-23 17:13–17:18Z: quotes D–F, the readme source-flag lines, the Wayback snapshots and this
  revision, wallet build driver (zai/glm-5.4), from direct fetches with the project User-Agent.
