"""3개월 실측 교통으로 시간 순서가 지켜진 15·30분 예측 시험을 실행합니다."""
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from Validation.weather import attach_weather

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'Data/validation_20261208/prediction'
TZ = 'Europe/Helsinki'


def build_examples(traffic, horizon_minutes):
    if horizon_minutes not in (15, 30):
        raise ValueError('이 검증은 15분·30분 예측만 지원합니다.')
    frame = traffic.sort_values(['station_id', 'direction', 'window_start_utc']).reset_index(drop=True).copy()
    if frame.duplicated(['station_id', 'direction', 'window_start_utc']).any():
        raise ValueError('같은 관측소·방향·5분 구간이 중복됐습니다.')
    for col in ['window_start_utc', 'window_end_utc']:
        frame[col] = pd.to_datetime(frame[col], utc=True, errors='raise')
    if not ((frame.window_end_utc-frame.window_start_utc) == pd.Timedelta(minutes=5)).all():
        raise ValueError('입력은 고정 5분 집계여야 합니다.')
    frame['origin'] = frame['window_end_utc']
    group = frame.groupby(['station_id', 'direction'], sort=False)
    frame['station_code'] = pd.Categorical(frame.station_id).codes
    traffic_cols = ['station_code', 'direction', 'speed_kmh', 'flow_count']
    for minutes in [5, 10, 15, 30, 60]:
        steps = minutes//5
        contiguous = (frame.origin-group.origin.shift(steps)) == pd.Timedelta(minutes=minutes)
        for source, prefix in [('speed_kmh','speed'), ('flow_count','flow')]:
            col = f'{prefix}_lag{minutes}'
            frame[col] = group[source].shift(steps).where(contiguous)
            traffic_cols.append(col)
    for source, prefix in [('speed_kmh','speed'), ('flow_count','flow')]:
        frame[f'{prefix}_mean15'] = frame[[source, f'{prefix}_lag5', f'{prefix}_lag10']].mean(axis=1)
        traffic_cols.append(f'{prefix}_mean15')
    future_start = group.window_start_utc.shift(-horizon_minutes//5)
    target_exists = (future_start-frame.window_start_utc) == pd.Timedelta(minutes=horizon_minutes)
    frame['target_speed'] = group.speed_kmh.shift(-horizon_minutes//5).where(target_exists)
    frame['target_flow'] = group.flow_count.shift(-horizon_minutes//5).where(target_exists)
    frame['target_end'] = frame.origin + pd.Timedelta(minutes=horizon_minutes)
    local = frame.origin.dt.tz_convert(TZ)
    target_local = frame.target_end.dt.tz_convert(TZ)
    frame['local_day'] = local.dt.strftime('%Y-%m-%d')
    frame['weekday'] = local.dt.day_of_week
    minute = local.dt.hour*60+local.dt.minute
    frame['time_sin'] = np.sin(2*np.pi*minute/1440)
    frame['time_cos'] = np.cos(2*np.pi*minute/1440)
    frame['weekend'] = (frame.weekday >= 5).astype(int)
    # 이번 기간의 핀란드 공휴일은 10월31일입니다. 다른 연도에는 공식 달력을 다시 확인합니다.
    frame['public_holiday'] = (local.dt.strftime('%Y-%m-%d') == '2026-10-31').astype(int)
    frame['target_weekday'] = target_local.dt.day_of_week
    frame['target_slot'] = (target_local.dt.hour*60+target_local.dt.minute)//5
    calendar_cols = ['weekday','time_sin','time_cos','weekend','public_holiday']
    return frame, {'traffic': traffic_cols, 'calendar': calendar_cols}


def partition_mask(frame, start, end):
    start_utc = pd.Timestamp(start, tz=TZ).tz_convert('UTC')
    end_utc = pd.Timestamp(end, tz=TZ).tz_convert('UTC')
    # 미래 정답이 다음 분할로 넘어가는 경계 표본도 제거합니다.
    return (frame.origin >= start_utc) & (frame.origin < end_utc) & (frame.target_end < end_utc)


def attach_network(frame, traffic):
    # 같은 시각에 끝난 다른 관측소 집계만 사용하며, 누락을 미래 값으로 메우지 않습니다.
    numeric = traffic.assign(flow_count=traffic.flow_count.astype(float))
    wide = numeric.pivot(index='window_end_utc',columns=['station_id','direction'],values=['speed_kmh','flow_count'])
    wide.columns = [f'network_{metric}_{sid}_{direction}' for metric,sid,direction in wide.columns]
    return frame.join(wide,on='origin'),wide.columns.tolist()


def training_columns(frame, requested):
    # 학습 기간에 한 번도 없었던 센서는 배울 정보가 없으므로 미래 값을 보고 열을 살리지 않습니다.
    return [column for column in requested if frame[column].notna().any()]


def regression_metrics(actual, predicted):
    actual, predicted = np.asarray(actual, dtype=float), np.asarray(predicted, dtype=float)
    good = np.isfinite(actual) & np.isfinite(predicted)
    if not good.any():
        return {'n':0, 'mae_kmh':None, 'rmse_kmh':None}
    error = actual[good]-predicted[good]
    return {'n':int(good.sum()), 'mae_kmh':float(np.abs(error).mean()), 'rmse_kmh':float(np.sqrt(np.mean(error**2)))}


def congestion_metrics(actual, predicted):
    # 40km/h는 이번 비교를 위한 설명용 기준입니다. 공식 혼잡 등급은 아닙니다.
    actual, predicted = np.asarray(actual) < 40, np.asarray(predicted) < 40
    tp, fp, fn = int((actual & predicted).sum()), int((~actual & predicted).sum()), int((actual & ~predicted).sum())
    return {'threshold_kmh':40, 'actual_positive':int(actual.sum()), 'predicted_positive':int(predicted.sum()),
            'precision':tp/(tp+fp) if tp+fp else 0., 'recall':tp/(tp+fn) if tp+fn else 0.,
            'f1':2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else 0.}


def seasonal_baseline(train, target):
    keys = ['station_id','direction','target_weekday','target_slot']
    lookup = train.groupby(keys, observed=True).target_speed.median().rename('prediction')
    result = target[keys].join(lookup, on=keys)['prediction']
    fallback = train.groupby(['station_id','direction']).target_speed.median()
    result = result.fillna(target[['station_id','direction']].join(fallback, on=['station_id','direction']).target_speed)
    return result.fillna(train.target_speed.median()).to_numpy()


def score_prediction(frame, predicted, persistence):
    result = regression_metrics(frame.target_speed, predicted)
    result['congestion'] = congestion_metrics(frame.target_speed, predicted)
    enough = frame.target_flow.fillna(0).to_numpy() >= 5
    result['target_at_least_5_vehicles'] = regression_metrics(frame.target_speed.to_numpy()[enough], np.asarray(predicted)[enough])
    onset = (frame.speed_kmh >= 40).to_numpy()
    result['congestion_when_currently_not_congested'] = congestion_metrics(frame.target_speed.to_numpy()[onset], np.asarray(predicted)[onset])
    per_day = pd.DataFrame({'day':frame.local_day.to_numpy(),
                            'mae_gain':np.abs(frame.target_speed.to_numpy()-persistence)-np.abs(frame.target_speed.to_numpy()-predicted)})
    daily = per_day.groupby('day').mae_gain.mean().to_numpy()
    rng = np.random.default_rng(20261208)
    boot = rng.choice(daily, size=(2000,len(daily)), replace=True).mean(axis=1)
    result['daily_mean_mae_gain_over_persistence_kmh'] = float(daily.mean())
    result['daily_bootstrap_95_percent_interval'] = np.quantile(boot,[.025,.975]).tolist()
    return result


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    traffic = pd.read_parquet(ROOT/'Data/validation_20261208/traffic/traffic_5min.parquet')
    weather = pd.read_parquet(ROOT/'Data/validation_20261208/weather/weather_hourly.parquet')
    results = {'split':{'train':'2026-09-01/2026-09-30','validation':'2026-10-01/2026-10-31','test':'2026-11-01/2026-11-30',
                         'timezone':TZ,'final_fit':'September + October after validation selection'},
               'target':'arithmetic mean of valid vehicle speeds in the 5-minute bin ending origin+horizon',
               'evaluation_filter':'current and target speed both finite; no imputed targets; same rows for every model',
               'weather_assumed_delay_minutes':60,'horizons':{},
               'limitations':['한 가을 시즌·10개 관측소 대상. 학습 이력이 없는 관측소는 별도 평가하지만 반복적인 공간 전이·다른 계절 검증은 아님',
                              '교통·기상 기록의 당시 전송/수정 이력이 없어 실시간 운영 지연을 재현하지 않음',
                              '사고/공사 사후 수정 이력은 이번 학습 입력에 사용하지 않음',
                              '5분 평균 속도 예측이며 개별 차량 위치·이동 궤적 예측이 아님']}
    results['started_utc'] = datetime.now(timezone.utc).isoformat()
    results['input_sha256'] = {name:hashlib.sha256((ROOT/path).read_bytes()).hexdigest() for name,path in {
        'traffic':'Data/validation_20261208/traffic/traffic_5min.parquet',
        'weather':'Data/validation_20261208/weather/weather_hourly.parquet'}.items()}
    results['random_seed'] = 20261208
    all_station_rows = []
    for horizon in (15,30):
        started = time.perf_counter()
        frame, groups = build_examples(traffic, horizon)
        frame, network_cols = attach_network(frame,traffic)
        attached = attach_weather(frame.origin, weather)
        for col in attached:
            frame[col] = attached[col].to_numpy()
        weather_cols = [c for c in attached if c != 'weather_observed_at']
        usable = frame.speed_kmh.notna() & frame.target_speed.notna()
        train = frame.loc[usable & partition_mask(frame,'2026-09-01','2026-10-01')].copy()
        valid = frame.loc[usable & partition_mask(frame,'2026-10-01','2026-11-01')].copy()
        test = frame.loc[usable & partition_mask(frame,'2026-11-01','2026-12-01')].copy()
        combined = pd.concat([train,valid],ignore_index=True)
        if min(len(train),len(valid),len(test)) == 0:
            raise ValueError('학습·검증·시험 중 빈 분할이 있습니다.')
        hresult = {'counts':{'total_grid':len(frame),'train':len(train),'validation':len(valid),'test':len(test),
                             'not_eligible_or_boundary':len(frame)-len(train)-len(valid)-len(test)},
                   'bounds':{name:{'origin_min':str(part.origin.min()),'origin_max':str(part.origin.max()),'target_end_max':str(part.target_end.max())}
                             for name,part in [('train',train),('validation',valid),('test',test)]},
                   'validation':{},'test':{}}
        hresult['station_direction_sample_counts'] = []
        for sid,direction in frame[['station_id','direction']].drop_duplicates().itertuples(index=False,name=None):
            hresult['station_direction_sample_counts'].append({'station_id':int(sid),'direction':int(direction),
                **{name:int(((part.station_id == sid) & (part.direction == direction)).sum())
                   for name,part in [('train',train),('validation',valid),('test',test)]}})
        hresult['weather_missing_percent_in_test'] = {c:float(test[c].isna().mean()*100) for c in weather_cols}
        seen_station = test.station_id.isin(combined.station_id.unique()).to_numpy()
        hresult['unseen_station_ids_in_test'] = sorted(set(test.station_id.astype(int))-set(combined.station_id.astype(int)))
        persistence = test.speed_kmh.to_numpy(dtype=float)
        predictions = {'persistence':persistence, 'weekday_time_median':seasonal_baseline(combined,test)}
        hresult['validation']['persistence'] = regression_metrics(valid.target_speed, valid.speed_kmh)
        hresult['validation']['weekday_time_median'] = regression_metrics(valid.target_speed, seasonal_baseline(train,valid))
        variants = {'traffic':groups['traffic'], 'traffic_calendar':groups['traffic']+groups['calendar'],
                    'traffic_calendar_weather':groups['traffic']+groups['calendar']+weather_cols,
                    'traffic_network_calendar_weather':groups['traffic']+network_cols+groups['calendar']+weather_cols}
        for name, columns in variants.items():
            dropped = [column for column in columns if not train[column].notna().any()]
            columns = training_columns(train,columns)
            candidates = []
            for rounds in (80,160):
                model = HistGradientBoostingRegressor(max_iter=rounds, learning_rate=.06, max_leaf_nodes=15,
                           min_samples_leaf=50,l2_regularization=10.,early_stopping=False,random_state=20261208,
                           categorical_features=['station_code','direction'])
                with threadpool_limits(limits=4):
                    model.fit(train[columns].astype(float),train.target_speed)
                    metrics = regression_metrics(valid.target_speed,model.predict(valid[columns].astype(float)))
                candidates.append({'rounds':rounds,**metrics})
                print(f'{horizon}min {name} rounds={rounds} validation MAE={metrics["mae_kmh"]:.4f}',flush=True)
            best = min(candidates,key=lambda c:c['mae_kmh'])
            model.set_params(max_iter=best['rounds'])
            with threadpool_limits(limits=4):
                model.fit(combined[columns].astype(float),combined.target_speed)
                predictions[name] = model.predict(test[columns].astype(float))
            joblib.dump({'model':model,'columns':columns,'station_ids':sorted(traffic.station_id.unique().tolist()),
                         'horizon_minutes':horizon,'training_cutoff_local':'2026-11-01'}, OUT/f'model_{horizon}min_{name}.joblib')
            hresult['validation'][name] = {'candidates':candidates,'selected_rounds':best['rounds'],'selected_mae_kmh':best['mae_kmh'],
                                           'dropped_unobserved_training_columns':dropped,'feature_count':len(columns)}
        best_name = min(hresult['validation'],key=lambda name:
                        hresult['validation'][name].get('selected_mae_kmh',hresult['validation'][name].get('mae_kmh')))
        hresult['selected_model_by_validation'] = best_name
        prediction_file = test[['station_id','direction','origin','target_end','target_speed','target_flow','speed_kmh','local_day']].copy()
        for name,predicted in predictions.items():
            hresult['test'][name] = score_prediction(test,predicted,persistence)
            hresult['test'][name]['trained_stations'] = regression_metrics(test.target_speed.to_numpy()[seen_station],np.asarray(predicted)[seen_station])
            hresult['test'][name]['unseen_stations'] = regression_metrics(test.target_speed.to_numpy()[~seen_station],np.asarray(predicted)[~seen_station])
            prediction_file[name] = predicted
            for (sid,direction),subset in prediction_file.groupby(['station_id','direction']):
                all_station_rows.append({'horizon_minutes':horizon,'model':name,'station_id':int(sid),'direction':int(direction),
                                         **regression_metrics(subset.target_speed,subset[name])})
        prediction_file.to_parquet(OUT/f'test_predictions_{horizon}min.parquet',index=False)
        hresult['wall_seconds'] = time.perf_counter()-started
        results['horizons'][str(horizon)] = hresult
        (OUT/'metrics.json').write_text(json.dumps(results,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
        print(f'{horizon}min complete: test rows={len(test)}, selected={best_name}',flush=True)
    pd.DataFrame(all_station_rows).to_csv(OUT/'per_station_metrics.csv',index=False,encoding='utf-8-sig')


if __name__ == '__main__':
    main()
