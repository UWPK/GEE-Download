"""
GEE 遥感数据处理模块
支持 Landsat 原始数据、Landsat Composite、Sentinel-2、HLS 数据源
"""

import ee
from constants import COUNTY_ASSET_ID, VIS_PARAMS as _VIS_PARAMS
from processors import HLSProcessor, LandsatProcessor, Sentinel2Processor
from processors.sentinel1 import Sentinel1Processor
from processors.base import SatelliteProcessor


class GEEProcessor:
    """GEE 数据处理类"""
    
    # 可视化参数：单一来源在 constants.VIS_PARAMS
    # （此前类内另有一份，两份 LST 量程还互相矛盾）
    VIS_PARAMS = _VIS_PARAMS

    def __init__(self):
        """初始化处理器"""
        self.county_data = ee.FeatureCollection(COUNTY_ASSET_ID)
        self.landsat_composite = self._load_landsat_composite()

        # 注意：这里**不再**持有卫星处理器单例。
        # 原实现每次请求都去改单例的 missions / max_cloud / qa_mask 等属性，
        # 而 Flask 以 threaded=True 运行 —— 两个并发请求会互相覆盖参数，
        # 静默产出错误数据源的影像；`if qa_mask is not None` 还会让串行请求
        # 沿用上一次的掩膜配置。处理器只是轻量参数容器，改为每次现场构造。
        
    def _load_landsat_composite(self):
        LandsatComposite = ee.ImageCollection('projects/forest-image-china/assets/China_Landsat_Yearly')
        for i in range(2, 15, 1):
            path = f'projects/forest-image-china{i}/assets/China_Landsat_Yearly'
            LandsatComposite = LandsatComposite.merge(ee.ImageCollection(path))

        for i in range(16, 34, 1):
            path = f'projects/forest-image-china{i}/assets/China_Landsat_Yearly'
            LandsatComposite = LandsatComposite.merge(ee.ImageCollection(path))

        LandsatComposite = LandsatComposite.merge(ee.ImageCollection('projects/ee-caiyt33-chinalandsatyearly/assets/China_Landsat_Yearly')) \
        .merge(ee.ImageCollection('projects/ee-caiyt33-chinalandsatyearly1/assets/China_Landsat_Yearly')) \
        .merge(ee.ImageCollection('projects/ee-caiyt331/assets/China_Landsat_Yearly')) \
        .merge(ee.ImageCollection('projects/ee-caiyt333232/assets/China_Landsat_Yearly')) \
        .merge(ee.ImageCollection('projects/extreme-tide-356507/assets/China_Landsat_Yearly')) \
        .merge(ee.ImageCollection('projects/gsw-china-monly/assets/China_Landsat_Yearly')) \
        .merge(ee.ImageCollection('projects/starry-runner-356802/assets/China_Landsat_Yearly'))
        collection = LandsatComposite
        return collection
    
    def get_roi(self, province=None, city=None, county=None):
        """获取 ROI 几何（多级过滤，解决重名问题）"""
        return self.get_roi_fc(province, city, county).geometry()

    def get_roi_fc(self, province=None, city=None, county=None):
        from services.roi_service import filter_admin_collection
        return filter_admin_collection(self.county_data, province, city, county)

    def get_roi_from_local_shp(self, shp_path):
        from services.roi_service import load_local_shp_collection
        return load_local_shp_collection(shp_path)

    def get_roi_from_asset(self, asset_id):
        from services.roi_service import load_asset_collection
        return load_asset_collection(asset_id, validate_size=False)
    
    def calculate_indices(self, img, roi=None, options=None):
        """
        计算并追加指数波段。

        本方法现在是 SatelliteProcessor.calculate_all_indices 的**唯一薄封装** ——
        此前这里另有一套平行实现（动态 p5/p95 的 FVC、内联的 SAR 指数、
        自己的 ee.Algorithms.If 分派），由 options['use_processor'] 切换，
        导致"预览"和"下载"两条链路算出的 FVC / RVI 数值不同，而且动态分位数的
        reduceRegion 会被 .map() 逐景执行 —— 这正是历史上
        "User memory limit exceeded" 的来源。

        参数:
            img: ee.Image
            roi: 保留形参以兼容既有调用（固定阈值口径下不再需要 ROI 统计）
            options: dict, 可选参数
                - selected_indices: list, 要计算的指数；None/空 = 全部
                - available_bands: list, 客户端已知的波段清单（推荐显式传入）
                - data_source: str, 数据源名；未给 available_bands 时用它推断
                - ndvi_min / ndvi_max: FVC 的 NDVI 端元，默认 constants 中的固定值
        """
        options = options or {}
        return SatelliteProcessor.calculate_all_indices(
            img,
            selected_indices=options.get('selected_indices'),
            available_bands=options.get('available_bands'),
            data_source=options.get('data_source'),
            ndvi_min=options.get('ndvi_min'),
            ndvi_max=options.get('ndvi_max'),
        )

    def prepare_collection_for_indices(self, collection, roi=None, selected_indices=None,
                                       data_source=None, available_bands=None):
        """
        在合成前为必须**逐景**计算的指数预先补波段。

        目前只有 LST_RTE 属于这一类：它依赖 QA_PIXEL 位运算和大气辅助波段，
        一旦 median()/mean() 合成后 QA_PIXEL 变成浮点就再也算不出来
        （历史报错：Image.bitwiseAnd: Bitwise operands must be integer only）。

        支持性判定全部在客户端完成 —— 不可算时直接原样返回集合，
        不会往计算图里塞一个注定失败的分支。
        """
        selected_set = set(selected_indices or [])
        if 'LST_RTE' not in selected_set:
            return collection

        if available_bands is None and data_source is not None:
            available_bands = SatelliteProcessor.produced_bands(data_source)
        if available_bands is not None and not SatelliteProcessor.supports_index(
            'LST_RTE', available_bands, data_source
        ):
            return collection

        def add_lst_rte(img):
            img = ee.Image(img)
            return img.addBands(SatelliteProcessor.calculate_lst_rte(img), None, True)

        return ee.ImageCollection(collection).map(add_lst_rte)
    
    def medoid(self, collection):
        """Medoid 合成方法。

        注意：调用方必须保证集合非空且各景波段一致 —— first() 在空集合上为 null，
        band_names 会直接抛错。composite_time_series 已在调用前做了 size 过滤。
        """
        collection = ee.ImageCollection(collection)
        band_names = ee.Image(collection.first()).bandNames()
        band_count = band_names.size()
        median = collection.median()
        
        def compute_diff(image):
            diff = ee.Image(image).subtract(median).pow(ee.Image.constant(2))
            return diff.reduce('sum').addBands(image)
        
        return collection.map(compute_diff).reduce(
            ee.Reducer.min(band_count.add(1))
        ).select(ee.List.sequence(1, band_count), band_names)
    
    def get_landsat_raw(self, roi, start_year, end_year, start_month, end_month, is_continuous=False, missions=None, max_cloud=100, qa_mask=None, bap_enabled=False):
        """
        获取 Landsat 原始影像集合 (L5/L7/L8/L9)

        Args:
            roi: 感兴趣区域
            start_year: 起始年份
            end_year: 结束年份
            start_month: 起始月份
            end_month: 结束月份
            is_continuous: 是否连续时间序列
            missions: Landsat 卫星列表，如 ['L9', 'L8', 'L7', 'L5']，默认为 ['L9', 'L8']
            max_cloud: 最大云量百分比（默认100，即不筛选）
            qa_mask: QA掩膜配置字典

        使用 LandsatProcessor 进行统一预处理
        """
        if missions is None:
            missions = ['L9', 'L8']

        # 每次请求现场构造，避免并发状态串味
        processor = LandsatProcessor(missions=missions, max_cloud=max_cloud, qa_mask=qa_mask)
        processor.bap_enabled = bap_enabled
        return processor.get_collection(
            roi, start_year, end_year, start_month, end_month, is_continuous
        )

    def get_landsat_raw_by_date(self, roi, start_date, end_date, missions=None, max_cloud=100, qa_mask=None, bap_enabled=False):
        """
        按精细日期范围获取 Landsat 原始影像集合

        Args:
            roi: 感兴趣区域
            start_date: 起始日期，格式 'YYYY-MM-DD'
            end_date: 结束日期，格式 'YYYY-MM-DD'
            missions: Landsat 卫星列表
            max_cloud: 最大云量百分比
            qa_mask: QA掩膜配置字典

        Returns:
            ee.ImageCollection: 指定日期范围内的影像集合
        """
        if missions is None:
            missions = ['L9', 'L8']

        processor = LandsatProcessor(missions=missions, max_cloud=max_cloud, qa_mask=qa_mask)
        processor.bap_enabled = bap_enabled
        return processor.get_collection_by_date(roi, start_date, end_date)

    def get_landsat_composite(self, roi, start_year, end_year):
        """获取 Landsat Composite 数据（仅年度，忽略月份参数）"""
        # Landsat Composite 的波段映射
        BANDS = ['B1', 'B2', 'B3', 'B4', 'B5', 'B7']
        STD_NAMES = ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2']
        
        def apply_scale_factors(image):
            """应用缩放因子"""
            optical = image.select('B.').multiply(0.0001)
            return image.addBands(optical, None, True)
        
        def normalize_bands(image):
            """把 B1..B7 重命名为标准波段名。

            这里不再用 ee.Algorithms.If 做"两种命名都兼容"的防御 ——
            两个分支都会被服务端求值，在标准命名的影像上求 select(['B1',...])
            会直接报错。而且上面的 apply_scale_factors 已经用 select('B.')
            硬性要求了 B1..B7 命名，所以"已是标准名"那条分支本就不可达。
            """
            return image.select(BANDS, STD_NAMES)
        
        def process_year(year):
            """处理单个年份"""
            # 8月1日代表该年的数据
            start_date_ee = ee.Date.fromYMD(year, 8, 1)
            end_date_ee = ee.Date.fromYMD(year, 8, 28)
            
            img = self.landsat_composite \
                .filterDate(start_date_ee, end_date_ee) \
                .filterBounds(roi) \
                .map(apply_scale_factors) \
                .map(normalize_bands) \
                .median() \
                .clip(roi) \
                .set('data_source', 'LandsatComposite') \
                .set('year', year) \
                .set('system:time_start', start_date_ee.millis())
            return img
        
        # 按年份处理
        years = ee.List.sequence(start_year, end_year)
        img_collection = ee.ImageCollection.fromImages(years.map(process_year).flatten())
        
        # 过滤掉没有任何波段的影像（例如某年该区域无数据导致 median 为空）
        def _set_band_count(img):
            img = ee.Image(img)
            return img.set('band_count', img.bandNames().length())
        img_collection = img_collection.map(_set_band_count).filter(ee.Filter.gt('band_count', 0))
        
        return img_collection

    def get_sentinel2(self, roi, start_year, end_year, start_month, end_month, is_continuous=False, max_cloud=100, cloud_threshold=0.80, bap_enabled=False):
        """
        获取 Sentinel-2 影像集合

        Args:
            roi: 感兴趣区域
            start_year: 起始年份
            end_year: 结束年份
            start_month: 起始月份
            end_month: 结束月份
            is_continuous: 是否连续时间序列
            max_cloud: 最大云量百分比（默认100，即不筛选）
            cloud_threshold: Cloud Score Plus 阈值（默认0.80）

        使用 Sentinel2Processor 进行统一预处理 (Cloud Score Plus 云掩膜)
        """
        processor = Sentinel2Processor(
            platform='ALL', cloud_threshold=cloud_threshold, max_cloud=max_cloud
        )
        processor.bap_enabled = bap_enabled
        return processor.get_collection(
            roi, start_year, end_year, start_month, end_month, is_continuous
        )

    def get_sentinel2_by_date(self, roi, start_date, end_date, max_cloud=100, cloud_threshold=0.80, bap_enabled=False):
        """
        按精细日期范围获取 Sentinel-2 影像集合

        Args:
            roi: 感兴趣区域
            start_date: 起始日期，格式 'YYYY-MM-DD'
            end_date: 结束日期，格式 'YYYY-MM-DD'
            max_cloud: 最大云量百分比
            cloud_threshold: Cloud Score Plus 阈值

        Returns:
            ee.ImageCollection: 指定日期范围内的影像集合
        """
        processor = Sentinel2Processor(
            platform='ALL', cloud_threshold=cloud_threshold, max_cloud=max_cloud
        )
        processor.bap_enabled = bap_enabled
        return processor.get_collection_by_date(roi, start_date, end_date)

    def get_hls(self, roi, start_year, end_year, start_month, end_month, is_continuous=False,
                data_source='HLS融合', max_cloud=100, fmask_mask=None):
        """获取 HLS 时序影像集合。"""
        processor = HLSProcessor(
            data_source=data_source, max_cloud=max_cloud, fmask_mask=fmask_mask
        )
        return processor.get_collection(
            roi, start_year, end_year, start_month, end_month, is_continuous
        )

    def get_hls_by_date(self, roi, start_date, end_date, data_source='HLS融合', max_cloud=100, fmask_mask=None):
        """按日期范围获取 HLS 影像集合。"""
        processor = HLSProcessor(
            data_source=data_source, max_cloud=max_cloud, fmask_mask=fmask_mask
        )
        return processor.get_collection_by_date(roi, start_date, end_date)

    def get_sentinel1(self, roi, start_year, end_year, start_month, end_month, is_continuous=False,
                      instrument_mode='IW', orbit_pass=None, polarization='DV',
                      speckle_radius=30):
        """
        获取 Sentinel-1 SAR 影像集合

        Args:
            roi: 感兴趣区域
            start_year/end_year: 起止年份
            start_month/end_month: 起止月份
            is_continuous: 是否连续时间序列
            instrument_mode: 仪器模式 'IW'/'EW'/'SM'
            orbit_pass: 轨道方向 'ASCENDING'/'DESCENDING'/None
            polarization: 'DV'(VV+VH) / 'SV'(VV) / 'DH'(HH+HV)
            speckle_radius: 斑点滤波半径（米）
        """
        processor = Sentinel1Processor(
            instrument_mode=instrument_mode, orbit_pass=orbit_pass,
            polarization=polarization, speckle_radius=speckle_radius
        )
        return processor.get_collection(
            roi, start_year, end_year, start_month, end_month, is_continuous
        )

    def get_sentinel1_by_date(self, roi, start_date, end_date,
                              instrument_mode='IW', orbit_pass=None, polarization='DV',
                              speckle_radius=30):
        """
        按精细日期范围获取 Sentinel-1 SAR 影像集合
        """
        processor = Sentinel1Processor(
            instrument_mode=instrument_mode, orbit_pass=orbit_pass,
            polarization=polarization, speckle_radius=speckle_radius
        )
        return processor.get_collection_by_date(roi, start_date, end_date)

    def _build_time_slices(self, start_year, end_year, start_month, end_month, time_granularity, is_continuous, year_step=1):
        """根据用户的时间设置构建时间片段元数据。窗口在纯 Python 里生成，ee.Date 只在这里转换。"""
        from services.time_window_service import build_optical_time_slices

        time_slices = []
        for item in build_optical_time_slices(
            start_year, end_year, start_month, end_month,
            time_granularity, is_continuous, year_step=year_step,
        ):
            start_date = ee.Date.fromYMD(*item['start'])
            time_slices.append({
                'year': item['year'],
                'month': item['month'],
                'label': item['label'],
                'start': start_date,
                'end': start_date.advance(item['advance'], 'month'),
            })
        return time_slices
    
    
    # qualityMosaic 的质量波段选择规则（客户端判定）：
    # Sentinel-2 系列有 Cloud Score+ 的 cs_cdf（越大越晴空）；
    # 其余光学数据源用 NDVI（越大越好）；SAR 没有可用的质量指标。
    QUALITY_BAND_BY_SOURCE = {
        'Sentinel-2': 'cs_cdf',
    }

    def _quality_score_builder(self, data_source, available_bands):
        """
        返回一个给影像加 quality_score 波段的函数；不支持则返回 None。

        原实现用 ee.Algorithms.If 在 cs_cdf 与 NDVI 之间二选一 —— 两个分支
        都会被服务端求值，所以 Landsat 上求 select('cs_cdf') 必然报错，
        Sentinel-1 上求 normalizedDifference(['NIR','Red']) 也必然报错。
        也就是说 qualityMosaic 此前对 Landsat / SAR 是直接不可用的。
        """
        bands = set(available_bands or [])
        quality_band = self.QUALITY_BAND_BY_SOURCE.get(data_source)
        if quality_band and quality_band in bands:
            return lambda img: ee.Image(img).addBands(
                ee.Image(img).select(quality_band).rename('quality_score')
            )
        if {'NIR', 'Red'} <= bands:
            return lambda img: ee.Image(img).addBands(
                ee.Image(img).normalizedDifference(['NIR', 'Red']).rename('quality_score')
            )
        return None

    def composite_time_series(self, collection, start_year, end_year, start_month, end_month,
                              roi, method='Median', time_granularity='按年度',
                              is_continuous=False, year_step=1,
                              data_source=None, available_bands=None, bap_params=None):
        """
        生成时间序列合成
        返回: (multi_year_composite, indexed_collection, time_slices)

        Args:
            data_source / available_bands: 供 qualityMosaic 在客户端决定质量波段。
                不传时按"有 NIR+Red 就用 NDVI"推断；仍不可用则回落 median。
        """
        if available_bands is None and data_source is not None:
            available_bands = SatelliteProcessor.produced_bands(data_source)
        # 未提供任何线索时，保守假设是光学数据（含 NIR/Red）
        quality_builder = self._quality_score_builder(
            data_source, available_bands if available_bands is not None else ['NIR', 'Red']
        )

        # 定义合成处理函数
        def _apply_composite(col, method_name, window=None):
            if method_name == 'BAP':
                from services.bap import composite_bap
                from services.time_window_service import season_end_year
                from gee_tool.catalog import BAP_DEFAULTS
                params = bap_params or {}
                last_year = season_end_year(start_year, end_year, start_month, end_month, is_continuous)
                start = multi_year_start
                end = ee.Date.fromYMD(last_year, end_month, 1).advance(1, 'month')
                if params.get('time_mode') == 'date_range':
                    start = ee.Date(params['start_date'])
                    end = ee.Date(params['end_date']).advance(1, 'day')
                if window:
                    start = ee.Date(start.millis().max(window['start'].millis()))
                    end = ee.Date(end.millis().min(window['end'].millis()))
                return composite_bap(col, start, end, params.get('bap', BAP_DEFAULTS), data_source)
            if method_name == 'Median':
                return col.median()
            elif method_name == 'Mean':
                return col.mean()
            elif method_name == 'Min':
                return col.min()
            elif method_name == 'Medoid':
                return self.medoid(col)
            elif method_name == 'qualityMosaic':
                if quality_builder is None:
                    # 该数据源没有可用的质量指标（例如 Sentinel-1），
                    # 回落到 median 而不是抛错
                    return col.median()
                return col.map(quality_builder).qualityMosaic('quality_score')
            else:
                return col.median()

        # 1. 多年合成
        multi_year_start = ee.Date.fromYMD(start_year, start_month, 1)
        multi_year = _apply_composite(collection, method)
        multi_year = multi_year.clip(roi).set({
            'year': start_year,
            'month': start_month,
            'label': f"{start_year}-{start_month:02d}_{end_year}-{end_month:02d}",
            'system:time_start': multi_year_start.millis()
        })
            
        indexed_collection = None
        time_slices = []
        
        if time_granularity in ['按年度', '按月度']:
            time_slices = self._build_time_slices(
                start_year, end_year, start_month, end_month, time_granularity, is_continuous, year_step=year_step
            )
        
        if time_granularity == '按年度':
            year_images = []
            for slice_info in time_slices:
                y_col = collection.filterDate(slice_info['start'], slice_info['end'])
                y_img = _apply_composite(y_col, method, slice_info)
                y_img = y_img.clip(roi).set({
                    'year': slice_info['year'],
                    'label': slice_info['label'],
                    'system:time_start': slice_info['start'].millis()
                })
                year_images.append(y_img)
            indexed_collection = ee.ImageCollection.fromImages(year_images) if year_images else ee.ImageCollection([])
            
        elif time_granularity == '按月度':
            month_images = []
            for slice_info in time_slices:
                ym_col = collection.filterDate(slice_info['start'], slice_info['end'])
                ym_img = _apply_composite(ym_col, method, slice_info)
                ym_img = ym_img.clip(roi).set({
                    'year': slice_info['year'],
                    'month': slice_info['month'],
                    'label': slice_info['label'],
                    'system:time_start': slice_info['start'].millis()
                })
                month_images.append(ym_img)
            indexed_collection = ee.ImageCollection.fromImages(month_images) if month_images else ee.ImageCollection([])
            
        # 过滤掉没有波段的空影像
        if indexed_collection:
            def set_band_count(img):
                return img.set('band_count', img.bandNames().length())
            indexed_collection = indexed_collection.map(set_band_count).filter(ee.Filter.gt('band_count', 0))
             
        return multi_year, indexed_collection, time_slices

