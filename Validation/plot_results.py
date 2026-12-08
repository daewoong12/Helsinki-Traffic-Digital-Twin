"""검증 결과 표를 보고서용 그림으로 만듭니다. 모델을 다시 학습하지 않습니다."""
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT/'Data/validation_20261208'
OUT = DATA/'figures'


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    plt.rcParams.update({'font.family':'Malgun Gothic','axes.unicode_minus':False,'font.size':11,
                         'axes.spines.top':False,'axes.spines.right':False,'figure.facecolor':'white'})
    traffic = pd.read_parquet(DATA/'traffic/traffic_5min.parquet')
    traffic['date'] = traffic.window_start_utc.dt.tz_convert('Europe/Helsinki').dt.strftime('%m-%d')
    traffic['observed'] = traffic.speed_kmh.notna().astype(float)
    traffic.loc[traffic.quality_status == 'not_yet_started','observed'] = np.nan
    table = traffic.groupby(['station_id','date'])['observed'].mean().unstack()*100
    stations = json.loads((DATA/'traffic/stations.json').read_text(encoding='utf-8'))
    stations.sort(key=lambda x:(x['road_section'],x['section_distance_m']))
    table = table.reindex([s['id'] for s in stations])
    cmap = plt.get_cmap('RdYlGn').copy()
    cmap.set_bad('#e5e7eb')
    fig,ax = plt.subplots(figsize=(14,5.5),layout='constrained')
    im = ax.imshow(table,aspect='auto',vmin=0,vmax=100,cmap=cmap)
    ax.set_yticks(range(len(stations)),[f"{s['id']}  {s['name'].replace('_Wavetronix','').split('_')[-1]}" for s in stations])
    ticks = [i for i,d in enumerate(table.columns) if d.endswith('-01') or d.endswith('-15')]
    ax.set_xticks(ticks,[table.columns[i] for i in ticks])
    ax.set_title('Ring I · 날짜별 속도 관측 가능 비율',loc='left',fontsize=18,pad=15)
    ax.set_xlabel('헬싱키 현지 날짜 · 양방향 5분 구간 기준 · 회색은 관측소 시작 전')
    fig.colorbar(im,ax=ax,label='유효 속도가 있는 구간 (%)',shrink=.85)
    fig.savefig(OUT/'traffic_coverage.png',dpi=160)
    plt.close(fig)

    results = json.loads((DATA/'prediction/metrics.json').read_text(encoding='utf-8'))
    names = ['persistence','weekday_time_median','traffic','traffic_calendar','traffic_calendar_weather','traffic_network_calendar_weather']
    labels = ['현재 속도\n유지','요일·시간\n중앙값','교통\n이력','교통\n+달력','교통·달력\n+기상','다른 관측소\n까지 추가']
    fig,axes = plt.subplots(2,2,figsize=(15,10),layout='constrained',gridspec_kw={'height_ratios':[1,1.05]})
    for column,horizon in enumerate(['15','30']):
        result = results['horizons'][horizon]
        pred = pd.read_parquet(DATA/f'prediction/test_predictions_{horizon}min.parquet')
        # 그림이 다른 실행의 지표와 섞이지 않았는지 독립적으로 다시 계산합니다.
        actual_mae = float((pred.target_speed-pred.persistence).abs().mean())
        assert len(pred) == result['test']['persistence']['n']
        assert np.isclose(actual_mae,result['test']['persistence']['mae_kmh'])
        values = [result['test'][n]['mae_kmh'] for n in names]
        best = result['selected_model_by_validation']
        colors = ['#168673' if n == best else '#8397b0' for n in names]
        ax = axes[0,column]
        bars = ax.bar(labels,values,color=colors,width=.68)
        ax.bar_label(bars,labels=[f'{v:.2f}' for v in values],padding=4)
        ax.set_ylim(0,max(values)*1.2)
        ax.set_ylabel('평균 절대 오차 MAE (km/h)')
        ax.set_title(f'{horizon}분 예측 · 11월 시험',loc='left',fontsize=15)
        ax.grid(axis='y',alpha=.15)
        ax.set_axisbelow(True)
        daily = pd.DataFrame({'date':pd.to_datetime(pred.local_day),
                              'baseline':(pred.target_speed-pred.persistence).abs(),
                              'selected':(pred.target_speed-pred[best]).abs()}).groupby('date').mean()
        ax = axes[1,column]
        ax.plot(daily.index,daily.baseline,label='현재 속도 유지',color='#8397b0',linewidth=2)
        ax.plot(daily.index,daily.selected,label='10월 검증으로 선택한 방식',color='#168673',linewidth=2)
        ax.set_ylabel('날짜별 MAE (km/h)')
        ax.set_xlabel('11월 시험 날짜')
        ax.grid(alpha=.15)
        ax.tick_params(axis='x',rotation=25)
        ax.legend(fontsize=10)
    fig.suptitle('같은 시험 표본으로 비교한 예측 오차 · 낮을수록 좋음',fontsize=19,x=.02,ha='left')
    fig.savefig(OUT/'prediction_comparison.png',dpi=160)
    plt.close(fig)
    print(str(OUT/'traffic_coverage.png'))
    print(str(OUT/'prediction_comparison.png'))


if __name__ == '__main__':
    main()
