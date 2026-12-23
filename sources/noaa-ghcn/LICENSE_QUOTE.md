# License quote — NOAA GHCN-Daily

Status: **QUOTE CAPTURED at NOAA level; OWNER APPROVAL PENDING.** No NCEI-specific statement on
commercial use or redistribution of GHCN-Daily was located (see "Gap"). This source must not serve
public traffic until the owner approves it (plan §2.3 rule 3). Nothing here is approved.

## Verbatim quotes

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

## Gap

- No page on ncei.noaa.gov reachable on 2026-12-23 states commercial-use or redistribution terms
  for GHCN-Daily. Checked: `/pub/data/ghcn/daily/readme.txt` 200 (quote B), `/privacy` 200 (says only
  that NCEI data presented using Google Maps / Google Earth are in the public domain), `/cdo-web/` 200
  (free access to the archive), `/about-us` 200, `/products/land-based-station-data` 404,
  `/citation` 404, `/support/access-data-service-api` 404.
- `www.noaa.gov` (`/disclaimer`, `/copyright`, `/information-technology/open-data-disclaimer`) answered
  CloudFront "403 Request blocked" to this client, so any NOAA-wide open-data statement on that host
  was not read. Quote A comes from another NOAA line office's site and is offered as NOAA's general
  position, not as an NCEI statement.
- Quote A says "information on government servers"; it does not use the word "commercial". Whether it
  is sufficient for a paid API built on NCEI data is the owner's call (lane P review first).

## Source

| Quote | URL | Fetched (UTC) | HTTP | Wayback |
|---|---|---|---|---|
| A | https://www.gml.noaa.gov/about/disclaimer.html | 2026-12-23T16:52Z | 200 | save attempt failed (see ops notes) (save requested 2026-12-23T16:55:09Z) |
| B | https://www.ncei.noaa.gov/pub/data/ghcn/daily/readme.txt | 2026-12-23T16:49Z | 200 | not snapshotted |
| C | https://www.weather.gov/disclaimer | 2026-12-23T16:52Z | 200 | not snapshotted |

Other snapshot: https://web.archive.org/web/20261223165108/https://www.noaa.gov/disclaimer
(one save attempt at 2026-12-23T16:51:07Z of the link in NCEI's footer; that page is
"Disclaimer for external Web links" and carries no data terms).

## TODO

- [ ] Lane P reviews; owner approves or rejects (or asks for an NCEI-specific statement).
