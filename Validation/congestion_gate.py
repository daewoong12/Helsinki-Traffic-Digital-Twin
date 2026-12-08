"""새 12월 자료에서 '현재 정상 → 15/30분 뒤 혼잡' 경보를 평가합니다."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score, precision_recall_curve
from threadpoolctl import threadpool_limits

from Validation.evaluate_forecast import build_examples, attach_network, partition_mask, training_columns
from Validation.weather import attach_weather

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'Data/preflight_20261208/prediction'
SEED = 20261208


def alert_metrics(actual, predicted):
    actual, predicted = np.asarray(actual, dtype=bool), np.asarray(predicted, dtype=bool)
    if actual.shape != predicted.shape:
        raise ValueError('정답과 경보 수가 다릅니다.')
    tp, fp, fn = int((actual & predicted).sum()), int((~actual & predicted).sum()), int((actual & ~predicted).sum())
    return {'n':len(actual), 'actual_positive':int(actual.sum()), 'predicted_positive':int(predicted.sum()),
            'true_positives':tp, 'false_positives':fp, 'false_negatives':fn,
            'precision':tp/(tp+fp) if tp+fp else None, 'recall':tp/(tp+fn) if tp+fn else None,
            'f1':2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None}


def choose_threshold(actual, probability):
    actual, probability = np.asarray(actual, dtype=bool), np.asarray(probability, dtype=float)
    if not actual.any() or not np.isfinite(probability).all():
        raise ValueError('임계값 선택에는 양성 정답과 유한한 확률이 필요합니다.')
    precision, recall, thresholds = precision_recall_curve(actual, probability)
    f1 = np.divide(2*precision[:-1]*recall[:-1], precision[:-1]+recall[:-1],
                   out=np.zeros(len(thresholds)), where=(precision[:-1]+recall[:-1])>0)
    allowed = np.flatnonzero(precision[:-1] >= .30)
    if not len(allowed):
        return {'threshold':1.000001, 'constraint_met':False, 'metrics':alert_metrics(actual, np.zeros(len(actual),bool))}
    # 10월 검증 자료에서만 정밀도 30% 이상인 F1 최댓값을 고릅니다.
    picked = max(allowed, key=lambda i:(f1[i], precision[i], thresholds[i]))
    threshold = float(thresholds[picked])
    return {'threshold':threshold, 'constraint_met':True, 'metrics':alert_metrics(actual, probability >= threshold)}


def alarm_episodes(frame, predicted, actual):
    rows = frame[['station_id','direction','origin']].copy()
    rows['alarm'], rows['actual'] = np.asarray(predicted,bool), np.asarray(actual,bool)
    rows = rows.sort_values(['station_id','direction','origin'])
    same = rows.station_id.eq(rows.station_id.shift()) & rows.direction.eq(rows.direction.shift())
    contiguous = same & rows.origin.diff().eq(pd.Timedelta(minutes=5))
    starts = rows.alarm & ~(rows.alarm.shift(fill_value=False) & contiguous)
    rows['episode'] = starts.cumsum()
    truth = rows.loc[rows.alarm].groupby('episode').actual.any()
    days = rows.assign(day=rows.origin.dt.tz_convert('Europe/Helsinki').dt.strftime('%Y-%m-%d'))
    station_days = len(days[['station_id','direction','day']].drop_duplicates())
    false_count = int((~truth).sum())
    return {'alarm_episodes':len(truth), 'false_alarm_episodes':false_count,
            'station_direction_days':station_days,
            'false_alarm_episodes_per_station_direction_day':false_count/station_days if station_days else None}


def prepare_examples(traffic, horizon):
    frame, groups = build_examples(traffic, horizon)
    frame['public_holiday'] = frame.local_day.isin(['2026-10-31','2026-12-06']).astype(int)
    frame['speed_change15'] = frame.speed_kmh-frame.speed_lag15
    frame['flow_change15'] = frame.flow_count.astype(float)-frame.flow_lag15.astype(float)
    groups['traffic'] += ['speed_change15','flow_change15']
    return frame, groups


def evaluate(frame, probability, threshold):
    truth = (frame.target_speed < 40).to_numpy()
    predicted = np.asarray(probability) >= threshold
    result = alert_metrics(truth, predicted)
    result.update(alarm_episodes(frame, predicted, truth))
    result['average_precision'] = float(average_precision_score(truth, probability)) if truth.any() else None
    result['positive_prevalence'] = float(truth.mean()) if len(truth) else None
    result['screening_numeric_pass'] = bool((result['recall'] or 0) >= .6 and (result['precision'] or 0) >= .3
                                           and result['false_alarm_episodes_per_station_direction_day'] <= 2)
    return result


def model(weight):
    return HistGradientBoostingClassifier(max_iter=120, learning_rate=.06, max_leaf_nodes=15,
             min_samples_leaf=50, l2_regularization=10, early_stopping=False, random_state=SEED,
             class_weight=weight, categorical_features=['station_code','direction'])


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    plan = {'target':'current speed >=40 km/h and speed in bin ending origin+horizon <40 km/h',
            'train':'2026-09-01/2026-09-30', 'validation':'2026-10-01/2026-10-31',
            'final_fit':'2026-09-01/2026-11-30', 'new_test_requested':'2026-12-01/2026-12-07',
            'threshold_selection':'October precision>=0.30 then maximum F1; weight chosen by October F1',
            'numeric_screening_only':{'recall_at_least':.6,'precision_at_least':.3,'false_alarm_episodes_per_station_direction_day_at_most':2},
            'variants':['traffic_calendar','network_weather','all_factor_exploratory'],
            'weights':[None,'balanced'], 'horizons':[15,30], 'random_seed':SEED,
            'limitations':['40km/h와 수치 통과선은 이번 연구 선별 기준이며 공식 기준/합의된 운영 SLA가 아님',
                '통과 수치만으로 다양한 계절·돌발 사고·실시간 전송 지연까지 검증됐다고 볼 수 없음',
                'all_factor_exploratory의 도로 속성은 8월31일 상태의 9월 공개본이며 정확한 공개시각과 이후 변경 이력이 없음',
                '공지 부재는 정상 상태가 아닌 미확인으로 유지하며 당시 확보 가능한 공지의 양성 신호만 사용',
                '기상은 관측시각 이후 60분 지연 가정, 당시 최초 도착/수정시각은 불명',
                '과거 고정5분 집계와 현재 API의 이동5분 집계 사이 운영 입력 검증은 별도']}
    (OUT/'prespecified_plan.json').write_text(json.dumps(plan,ensure_ascii=False,indent=2),encoding='utf-8')
    paths = {'old_traffic':ROOT/'Data/validation_20261208/traffic/traffic_5min.parquet',
             'new_traffic':ROOT/'Data/preflight_20261208/holdout/traffic/traffic_5min.parquet',
             'old_weather':ROOT/'Data/validation_20261208/weather/weather_hourly.parquet',
             'new_weather':ROOT/'Data/preflight_20261208/holdout/weather/weather_hourly.parquet',
             'notices':ROOT/'Data/preflight_20261208/factors/asof_features.parquet',
             'static':ROOT/'Data/preflight_20261208/factors/static_properties.parquet'}
    traffic = pd.concat([pd.read_parquet(paths['old_traffic']),pd.read_parquet(paths['new_traffic'])],ignore_index=True)
    weather = pd.concat([pd.read_parquet(paths['old_weather']),pd.read_parquet(paths['new_weather'])]).sort_index()
    weather = weather.loc[~weather.index.duplicated(keep='last')]
    notices = pd.read_parquet(paths['notices'])
    notice_cols = ['known_incident','known_roadwork','known_lane_restriction']
    notices = notices[['station_id','direction','origin',*notice_cols]].copy()
    for col in notice_cols:
        notices[col] = notices[col].astype('Float64').astype(float)
    road = pd.read_parquet(paths['static'])
    static_cols = ['lanes','speedlimit','merge']
    road = road[['station_id','direction',*static_cols]].copy()
    for col in static_cols:
        road[col] = pd.to_numeric(road[col],errors='coerce').astype(float)
    results = {'started_utc':datetime.now(timezone.utc).isoformat(), 'plan':plan,
               'input_sha256':{key:hashlib.sha256(path.read_bytes()).hexdigest() for key,path in paths.items()}, 'horizons':{}}
    for horizon in (15,30):
        frame, groups = prepare_examples(traffic,horizon)
        frame, network_cols = attach_network(frame,traffic)
        attached = attach_weather(frame.origin,weather)
        for col in attached:
            frame[col] = attached[col].to_numpy()
        weather_cols = [c for c in attached if c != 'weather_observed_at']
        frame = frame.merge(notices,on=['station_id','direction','origin'],how='left',validate='one_to_one')
        frame = frame.merge(road,on=['station_id','direction'],how='left',validate='many_to_one')
        frame['speed_limit_ratio'] = frame.speed_kmh/frame.speedlimit
        usable = frame.speed_kmh.ge(40) & frame.target_speed.notna()
        splits = {name:frame.loc[usable & partition_mask(frame,start,end)].copy() for name,start,end in [
            ('train','2026-09-01','2026-10-01'),('validation','2026-10-01','2026-11-01'),
            ('final_fit','2026-09-01','2026-12-01'),('test','2026-12-01','2026-12-08')]}
        train, valid, combined, test = (splits[k] for k in ['train','validation','final_fit','test'])
        if any(len(part)==0 for part in splits.values()):
            raise ValueError('빈 학습/검증/시험 분할입니다.')
        base = groups['traffic']+groups['calendar']
        variants = {'traffic_calendar':base, 'network_weather':base+network_cols+weather_cols,
                    'all_factor_exploratory':base+network_cols+weather_cols+notice_cols+static_cols+['speed_limit_ratio']}
        hresult = {'counts':{k:len(v) for k,v in splits.items()}, 'positive_counts':{k:int(v.target_speed.lt(40).sum()) for k,v in splits.items()},
                   'bounds':{k:{'origin_min':str(v.origin.min()),'origin_max':str(v.origin.max()),'target_end_max':str(v.target_end.max())} for k,v in splits.items()},
                   'validation':{},'test':{},'selected':{}}
        # 단순 경보도 같은 10월 기준으로 정하고 같은 12월 표본에서 비교합니다.
        baseline_valid = np.clip((60-valid.speed_kmh.to_numpy())/30,0,1)
        baseline_test = np.clip((60-test.speed_kmh.to_numpy())/30,0,1)
        baseline_choice = choose_threshold(valid.target_speed.lt(40),baseline_valid)
        hresult['selected']['speed_warning'] = baseline_choice
        hresult['test']['speed_warning'] = evaluate(test,baseline_test,baseline_choice['threshold'])
        predictions = test[['station_id','direction','origin','target_end','speed_kmh','target_speed','local_day']].copy()
        predictions['speed_warning_probability'] = baseline_test
        for name,requested in variants.items():
            cols = training_columns(train,requested)
            selections = []
            for weight in (None,'balanced'):
                estimator = model(weight)
                with threadpool_limits(limits=4):
                    estimator.fit(train[cols].astype(float),train.target_speed.lt(40))
                    probability = estimator.predict_proba(valid[cols].astype(float))[:,1]
                choice = choose_threshold(valid.target_speed.lt(40),probability)
                metrics = evaluate(valid,probability,choice['threshold'])
                choice.update({'class_weight':weight,'metrics':metrics})
                selections.append(choice)
                print(f'{horizon}min {name} weight={weight} validation F1={metrics["f1"]:.4f}',flush=True)
            selected = max(selections,key=lambda x:(x['metrics']['f1'] or 0,x['metrics']['precision'] or 0))
            hresult['validation'][name] = selections
            hresult['selected'][name] = {'columns':cols,'dropped_all_missing_in_initial_train':[c for c in requested if c not in cols],**selected}
            estimator = model(selected['class_weight'])
            with threadpool_limits(limits=4):
                estimator.fit(combined[cols].astype(float),combined.target_speed.lt(40))
                probability = estimator.predict_proba(test[cols].astype(float))[:,1]
            hresult['test'][name] = evaluate(test,probability,selected['threshold'])
            predictions[name+'_probability'] = probability
            predictions[name+'_alarm'] = probability >= selected['threshold']
            joblib.dump({'model':estimator,'columns':cols,'threshold':selected['threshold'],'plan':plan},OUT/f'{name}_{horizon}min.joblib')
        predictions.to_parquet(OUT/f'test_predictions_{horizon}min.parquet',index=False)
        per_direction = []
        for (station_id,direction),part in predictions.groupby(['station_id','direction']):
            per_direction.append({'station_id':int(station_id),'direction':int(direction),
                **evaluate(part,part['all_factor_exploratory_probability'].to_numpy(),
                           hresult['selected']['all_factor_exploratory']['threshold'])})
        (OUT/f'per_station_direction_{horizon}min.json').write_text(
            json.dumps(per_direction,ensure_ascii=False,indent=2),encoding='utf-8')
        results['horizons'][str(horizon)] = hresult
        (OUT/'metrics.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({'horizon':horizon,'test':hresult['test']},ensure_ascii=False),flush=True)
    results['finished_utc'] = datetime.now(timezone.utc).isoformat()
    (OUT/'metrics.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')


if __name__ == '__main__':
    main()
