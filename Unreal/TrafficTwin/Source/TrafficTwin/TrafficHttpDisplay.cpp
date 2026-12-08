#include "TrafficHttpDisplay.h"
#include "Engine/Engine.h"
#include "Engine/World.h"
#include "HttpModule.h"
#include "Interfaces/IHttpRequest.h"
#include "Interfaces/IHttpResponse.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "TimerManager.h"

DEFINE_LOG_CATEGORY_STATIC(LogTrafficHttp, Log, All);

ATrafficHttpDisplay::ATrafficHttpDisplay()
{
    PrimaryActorTick.bCanEverTick = true;
    PrimaryActorTick.TickInterval = 0.25f;
}

void ATrafficHttpDisplay::BeginPlay()
{
    Super::BeginPlay();
    UE_LOG(LogTrafficHttp, Display, TEXT("BeginPlay world=%s endpoint=%s"), *GetWorld()->GetName(), *Endpoint);
    GetWorldTimerManager().SetTimer(PollTimer, this, &ATrafficHttpDisplay::Fetch, 2.0f, true);
    Fetch();
}

void ATrafficHttpDisplay::EndPlay(const EEndPlayReason::Type EndPlayReason)
{
    GetWorldTimerManager().ClearTimer(PollTimer);
    if (PendingRequest.IsValid())
    {
        PendingRequest->OnProcessRequestComplete().Unbind();
        PendingRequest->CancelRequest();
        PendingRequest.Reset();
    }
    if (GEngine) GEngine->RemoveOnScreenDebugMessage(GetUniqueID());
    Super::EndPlay(EndPlayReason);
}

void ATrafficHttpDisplay::Tick(float DeltaSeconds)
{
    Super::Tick(DeltaSeconds);
    if (GEngine)
    {
        const FString Screen = FString::Printf(TEXT("TRAFFIC HTTP VALIDATION | station 23011 | response #%d\n%s"), ResponsesReceived, *StatusText);
        GEngine->AddOnScreenDebugMessage(uint64(GetUniqueID()), 1.0f, StatusColor, Screen, false, FVector2D(1.4f, 1.4f));
    }
}

void ATrafficHttpDisplay::Fetch()
{
    if (PendingRequest.IsValid()) return;
    PendingRequest = FHttpModule::Get().CreateRequest();
    PendingRequest->SetURL(Endpoint);
    PendingRequest->SetVerb(TEXT("GET"));
    PendingRequest->SetTimeout(8.0f);
    PendingRequest->OnProcessRequestComplete().BindUObject(this, &ATrafficHttpDisplay::OnResponse);
    if (!PendingRequest->ProcessRequest())
    {
        PendingRequest.Reset();
        StatusText = TEXT("CONNECTION_ERROR - request did not start");
        StatusColor = FColor::Red;
    }
}

void ATrafficHttpDisplay::OnResponse(FHttpRequestPtr Request, FHttpResponsePtr Response, bool bSucceeded)
{
    PendingRequest.Reset();
    LastHttpStatus = Response.IsValid() ? Response->GetResponseCode() : 0;
    ++ResponsesReceived;
    StatusColor = FColor::Red;
    // 실패하면 이전 정상 수치를 지워 현재 관측처럼 남지 않게 한다.
    if (!bSucceeded || !Response.IsValid())
        StatusText = TEXT("CONNECTION_ERROR - no current observation");
    else if (LastHttpStatus != 200)
        StatusText = FString::Printf(TEXT("SOURCE_ERROR - HTTP %d - no current observation"), LastHttpStatus);
    else if (!ParsePayload(Response->GetContentAsString(), FDateTime::UtcNow(), StatusText, StatusColor))
        StatusText = TEXT("INVALID_RESPONSE - no current observation");
    UE_LOG(LogTrafficHttp, Display, TEXT("Response=%d HTTP=%d %s"), ResponsesReceived, LastHttpStatus, *StatusText.Replace(TEXT("\n"), TEXT(" | ")));
}

bool ATrafficHttpDisplay::ParsePayload(const FString& Json, const FDateTime& Now, FString& Text, FColor& Color)
{
    Color = FColor::Red;
    TSharedPtr<FJsonObject> Root;
    if (!FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Json), Root) || !Root.IsValid()) return false;
    FString Status, Source, Evaluated;
    double Station;
    const TArray<TSharedPtr<FJsonValue>>* Rows;
    FDateTime EvaluatedAt;
    if (!Root->TryGetNumberField(TEXT("station_id"), Station) || Station != 23011
        || !Root->TryGetStringField(TEXT("status"), Status)
        || !Root->TryGetStringField(TEXT("source"), Source)
        || !Root->TryGetStringField(TEXT("evaluated_at"), Evaluated)
        || !FDateTime::ParseIso8601(*Evaluated, EvaluatedAt)
        || FMath::Abs((Now - EvaluatedAt).GetTotalSeconds()) > 20
        || !Root->TryGetArrayField(TEXT("directions"), Rows) || Rows->Num() != 2) return false;
    const bool bReplay = Source == TEXT("recorded");
    if ((!bReplay && Source != TEXT("digitraffic"))
        || (bReplay && !Status.StartsWith(TEXT("REPLAY")))
        || (!bReplay && Status.StartsWith(TEXT("REPLAY")))) return false;
    if (Status != TEXT("LIVE") && Status != TEXT("STALE") && Status != TEXT("INVALID")
        && Status != TEXT("REPLAY") && Status != TEXT("REPLAY_STALE") && Status != TEXT("REPLAY_INVALID")) return false;
    FString Lines;
    bool bStaleSensor = false;
    for (int32 Index = 0; Index < 2; ++Index)
    {
        const TSharedPtr<FJsonObject>* Row;
        if (!(*Rows)[Index]->TryGetObject(Row) || !Row->IsValid()) return false;
        double Direction;
        FString Quality;
        if (!(*Row)->TryGetNumberField(TEXT("direction"), Direction) || Direction != Index + 1
            || !(*Row)->TryGetStringField(TEXT("quality"), Quality)) return false;
        if (Quality != TEXT("OK") && Quality != TEXT("NO_TRAFFIC") && Quality != TEXT("STALE") && Quality != TEXT("INVALID")) return false;
        double Flow;
        const bool bNoTraffic = (*Row)->TryGetNumberField(TEXT("flow_veh_h"), Flow) && Flow == 0;
        FString Measures[2];
        FString Times[2];
        for (int32 Metric = 0; Metric < 2; ++Metric)
        {
            const TCHAR* Key = Metric == 0 ? TEXT("flow_veh_h") : TEXT("speed_kmh");
            const TCHAR* TimeKey = Metric == 0 ? TEXT("flow_measured_at") : TEXT("speed_measured_at");
            double Value;
            FDateTime MeasuredAt;
            const bool bNumber = (*Row)->TryGetNumberField(Key, Value);
            if (bNumber && (!FMath::IsFinite(Value) || Value < 0 || (Metric == 1 && Value > 250))) return false;
            if (!bNumber && Quality != TEXT("INVALID") && !(Metric == 1 && bNoTraffic)) return false;
            Measures[Metric] = bNumber ? FString::Printf(TEXT("%.0f"), Value) : TEXT("N/A");
            if ((*Row)->TryGetStringField(TimeKey, Times[Metric]) && FDateTime::ParseIso8601(*Times[Metric], MeasuredAt))
            {
                const double Age = (Now - MeasuredAt).GetTotalSeconds();
                if (Age < -30) return false;
                bStaleSensor |= Age > 600;
            }
            else if (Quality != TEXT("INVALID")) return false;
        }
        if (Quality == TEXT("INVALID") && !Status.Contains(TEXT("INVALID"))) return false;
        Lines += FString::Printf(TEXT("\nD%d: %s veh/h | %s km/h | %s\n  flow %s | speed %s"), Index + 1, *Measures[0], *Measures[1], *Quality, *Times[0], *Times[1]);
    }
    // 서버가 잘못 LIVE라고 보내도 측정 시각을 Unreal에서 다시 검사한다.
    if (bStaleSensor && !Status.Contains(TEXT("INVALID"))) Status = bReplay ? TEXT("REPLAY_STALE") : TEXT("STALE");
    Color = Status == TEXT("LIVE") ? FColor::Green : Status.Contains(TEXT("INVALID")) ? FColor::Red : FColor::Yellow;
    Text = FString::Printf(TEXT("%s | source=%s | checked %s%s"), *Status, *Source, *Evaluated, *Lines);
    return true;
}
