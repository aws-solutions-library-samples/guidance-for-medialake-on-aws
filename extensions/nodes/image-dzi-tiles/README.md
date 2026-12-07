# Generate Deep-Zoom Tiles

Pre-computes a Deep-Zoom (DZI) tile pyramid from a large image master using Sharp/libvips dzsave: 256px WebP tiles at multiple zoom levels, so viewers stream full-resolution detail progressively instead of downloading the master. Gated by a megapixel threshold (default 12MP) — smaller images skip tiling (the viewing proxy suffices). Output keys land under the media plane ({prefix}tiles/image.dzi + image_files/...), served unsigned via the cookie-gated /media/tiles/* CloudFront behavior.
