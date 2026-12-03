# Natural Earth physical geography

Public domain: https://www.naturalearthdata.com/about/terms-of-use/

Pinned source: https://github.com/nvkelso/natural-earth-vector/tree/v5.1.2/geojson

- ne_110m_land.geojson (land layer v4.0.0): Git blob 04811d72fff2701ec67587e30ad8942675b511e3; stored byte-for-byte.
- ne_110m_geography_regions_polys.geojson: Git blob fb34e30d3abc70d44c8458608aab28b03bbda5cb.
- ne_110m_geography_marine_polys.geojson: Git blob 63d4ca5f879ae640545b10373c6fae46f1a9d615.

Regional view rectangles in geographic_figures.py are derived from the English named physical-region feature bounding boxes in the latter two datasets, padded seven degrees on each side (minimum width 40 degrees, height 30 degrees), rounded outward to 10-degree increments and clamped to valid geographic coordinates. Features spanning more than 300 degrees longitude are excluded from regional views. World is the full longitude/latitude domain. Rectangles are illustrative extents, not claimed region boundaries. No political boundary layers, operational overlays, or external TeX assets are used.
