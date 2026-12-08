"""별도 시험 기간의 혼잡 경보 성능을 저장된 지표 그대로 그립니다."""
import json
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np


def main():
    root = Path(__file__).resolve().parents[1]/'Data/preflight_20261208/prediction'
    metrics = json.loads((root/'metrics.json').read_text(encoding='utf-8'))['horizons']
    assert set(metrics) == {'15','30'}
    plt.rcParams['font.family'] = 'Malgun Gothic'
    plt.rcParams['axes.unicode_minus'] = False
    names = ['traffic_calendar','network_weather','all_factor_exploratory']
    labels = ['교통·달력','+ 주변 교통·기상','+ 공사·도로 속성*']
    fig,axes = plt.subplots(1,2,figsize=(12,4.8),layout='constrained')
    for ax,key,title,target in zip(axes,['recall','precision'],['실제 혼잡 전환 중 미리 경고한 비율','발생시킨 경고 중 맞은 비율'],[60,30]):
        for offset,horizon,color in [(-.18,'15','#176f9c'),(.18,'30','#e59b35')]:
            values = [100*metrics[horizon]['test'][name][key] for name in names]
            assert all(0 <= value <= 100 for value in values)
            bars=ax.bar(np.arange(3)+offset,values,width=.34,color=color,label=f'{horizon}분 뒤')
            ax.bar_label(bars,labels=[f'{v:.1f}%' for v in values],padding=3,fontsize=10)
        ax.axhline(target,color='#7b4d75',linestyle='--',linewidth=1,label=f'연구 선별선 {target}%')
        ax.set(xticks=np.arange(3),xticklabels=labels,ylim=(0,85),ylabel='%',title=title)
        ax.grid(axis='y',alpha=.15)
        ax.set_axisbelow(True)
        ax.legend(loc='upper right',frameon=False,fontsize=9)
    fig.suptitle('새 12월 시험: 혼잡을 더 잡지만, 아직 절반 이상을 놓침',fontsize=15)
    fig.supxlabel('2026-12-01~06, Ring I 10곳 / 현재 ≥40 → 목표 시각 <40km/h인 5분 표본\n* 사고 입력은 학습 사례 부족으로 제외. 도로 속성 공개 시점·공지 누락 한계가 있는 탐색 실험.',fontsize=10)
    fig.savefig(root/'congestion_screening.png',dpi=160)
    plt.close(fig)


if __name__ == '__main__':
    main()
