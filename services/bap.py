"""Best available pixel scoring for Landsat and Sentinel-2."""

import ee


def _target_date(start, end, text):
    midpoint = start.advance(end.difference(start, 'day').divide(2), 'day')
    if not text:
        return midpoint
    if len(text) == 10:
        return ee.Date(text)

    month, day = (int(part) for part in text.split('-'))
    year = ee.Number(midpoint.get('year'))
    # For recurring dates, select the closest occurrence around the window centre.
    # February 29 uses February 28 in non-leap years.
    def occurrence(offset):
        january = ee.Date.fromYMD(year.add(offset), 1, 1)
        first = january.advance(month - 1, 'month')
        last_day = first.advance(1, 'month').advance(-1, 'day').get('day')
        return first.advance(ee.Number(day).min(last_day).subtract(1), 'day')

    candidates = [occurrence(-1), occurrence(0), occurrence(1)]
    best = candidates[0]
    for candidate in candidates[1:]:
        best = ee.Date(ee.Algorithms.If(
            candidate.difference(midpoint, 'day').abs().lt(best.difference(midpoint, 'day').abs()),
            candidate, best,
        ))
    return best


def composite_bap(collection, start, end, options, data_source):
    """Select one observation per pixel and optionally retain provenance bands."""
    collection = ee.ImageCollection(collection)
    start, end = ee.Date(start), ee.Date(end)
    target = _target_date(start, end, options.get('target_date', ''))
    duration = end.difference(start, 'day').max(1)
    # Preserve date ranking even when a fixed target falls outside this window.
    duration = duration.max(target.difference(start, 'day').abs()).max(target.difference(end, 'day').abs())
    distance_limit = float(options['cloud_distance_m'])
    weights = [float(options[key]) for key in (
        'date_weight', 'cloud_weight', 'atmosphere_weight', 'sensor_weight'
    )]
    total = sum(weights)
    weights = [weight / total for weight in weights]
    outputs = options.get('outputs') or []

    def score(image):
        image = ee.Image(image)
        optical = image.select(['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2'])
        valid = optical.mask().reduce(ee.Reducer.min())
        cloud = image.select('bap_aux_cloud').unmask(0)
        pixel_size = cloud.projection().nominalScale()
        radius = ee.Number(distance_limit).divide(pixel_size).ceil().max(1)
        distance = cloud.fastDistanceTransform(
            neighborhood=radius, units='pixels', metric='squared_euclidean'
        ).reproject(cloud.projection()).sqrt().multiply(pixel_size).unmask(distance_limit)
        cloud_score = distance.divide(distance_limit).clamp(0, 1)
        observed = ee.Date(image.get('system:time_start'))
        date_score = ee.Number(1).subtract(
            observed.difference(target, 'day').abs().divide(duration)
        ).max(0)
        sensor = image.select('bap_aux_sensor')
        # Rank Landsat generations while treating Sentinel-2 as one sensor family.
        if data_source == 'Sentinel-2':
            sensor_score = ee.Image.constant(1)
        else:
            sensor_score = sensor.remap([5, 7, 8, 9], [0.7, 0.75, 0.95, 1.0], 0)
        quality = (cloud_score.multiply(weights[1])
                   .add(ee.Image.constant(date_score).multiply(weights[0]))
                   .add(image.select('bap_aux_atmosphere').clamp(0, 1).multiply(weights[2]))
                   .add(sensor_score.multiply(weights[3]))
                   .rename('bap_score').toFloat().updateMask(valid))
        result = image.addBands(quality)
        if 'bap_date' in outputs:
            days = observed.difference(ee.Date('1970-01-01'), 'day').floor()
            result = result.addBands(ee.Image.constant(days).rename('bap_date').toFloat().updateMask(valid))
        if 'bap_sensor' in outputs:
            result = result.addBands(sensor.rename('bap_sensor').toFloat().updateMask(valid))
        return result

    scored = collection.map(score)
    selected = scored.qualityMosaic('bap_score')
    names = ee.Image(collection.first()).bandNames().removeAll(
        ee.List(['bap_aux_cloud', 'bap_aux_atmosphere', 'bap_aux_sensor'])
    ).cat(ee.List(outputs))
    result = selected.select(names)
    empty = ee.Image.constant(0).select([])
    return ee.Image(ee.Algorithms.If(collection.size().gt(0), result, empty))
