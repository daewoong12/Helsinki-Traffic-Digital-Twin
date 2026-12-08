#include "TrafficNetworkValidation.h"

#include "Camera/CameraActor.h"
#include "Camera/CameraComponent.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Engine/Canvas.h"
#include "Engine/Engine.h"
#include "Engine/GameViewportClient.h"
#include "EngineUtils.h"
#include "GameFramework/PlayerController.h"
#include "HAL/FileManager.h"
#include "HAL/PlatformMemory.h"
#include "HttpModule.h"
#include "Interfaces/IHttpRequest.h"
#include "Interfaces/IHttpResponse.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Misc/CommandLine.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Serialization/JsonSerializer.h"
#include "TimerManager.h"
#include "UObject/ConstructorHelpers.h"

DEFINE_LOG_CATEGORY_STATIC(LogTrafficNetwork, Log, All);

namespace
{
    constexpr int32 StationIds[] = {23118, 20036, 23116, 23126, 23145, 23146, 23147, 23148, 23149, 23011};
    const TCHAR* StationNames[] = {TEXT("Keilaniemi"), TEXT("Laajalahti"), TEXT("Leppävaara"), TEXT("Konala"),
        TEXT("Kannelmäki"), TEXT("Länsi-Pakila"), TEXT("Pakila"), TEXT("Pukinmäki"), TEXT("Malmi"), TEXT("Vartiokylä")};
    constexpr double MetersToCentimeters = 100.0;
    constexpr int32 BenchmarkVehicles = 100;
    const FTransform HiddenTransform(FRotator::ZeroRotator, FVector::ZeroVector, FVector::ZeroVector);

    bool Number(const FJsonObject& Object, const TCHAR* Key, double& Value, double Low, double High)
    {
        return Object.TryGetNumberField(Key, Value) && FMath::IsFinite(Value) && Value >= Low && Value <= High;
    }

    bool IsoTime(const FJsonObject& Object, const TCHAR* Key, FDateTime& Time)
    {
        FString Value;
        return Object.TryGetStringField(Key, Value) && FDateTime::ParseIso8601(*Value, Time);
    }

    FLinearColor Color(const TCHAR* Hex)
    {
        return FLinearColor::FromSRGBColor(FColor::FromHex(Hex));
    }

    FLinearColor StatusColor(const FString& Status)
    {
        if (Status == TEXT("LIVE")) return Color(TEXT("8DF6CD"));
        if (Status.Contains(TEXT("ERROR")) || Status.Contains(TEXT("INVALID"))) return Color(TEXT("FF9D91"));
        return Color(TEXT("F0CB82"));
    }

    FTransform CarTransform(const FVector& At, double Yaw)
    {
        return FTransform(FRotator(0, Yaw, 0), At + FVector(0, 0, 90), FVector(4.5, 1.8, 1.5));
    }
}

ATrafficNetworkValidation::ATrafficNetworkValidation()
{
    PrimaryActorTick.bCanEverTick = true;
    RootComponent = CreateDefaultSubobject<USceneComponent>(TEXT("Origin"));
    Roads = CreateDefaultSubobject<UInstancedStaticMeshComponent>(TEXT("Roads"));
    Ground = CreateDefaultSubobject<UInstancedStaticMeshComponent>(TEXT("Ground"));
    Anchors = CreateDefaultSubobject<UInstancedStaticMeshComponent>(TEXT("Anchors"));
    RecordedCars = CreateDefaultSubobject<UInstancedStaticMeshComponent>(TEXT("RecordedCars"));
    LoadCars = CreateDefaultSubobject<UInstancedStaticMeshComponent>(TEXT("LoadCars"));
    static ConstructorHelpers::FObjectFinder<UStaticMesh> Cube(TEXT("/Engine/BasicShapes/Cube.Cube"));
    for (UInstancedStaticMeshComponent* Mesh : {Roads.Get(), Ground.Get(), Anchors.Get(), RecordedCars.Get(), LoadCars.Get()})
    {
        Mesh->SetupAttachment(RootComponent);
        Mesh->SetStaticMesh(Cube.Object);
        Mesh->SetCollisionEnabled(ECollisionEnabled::NoCollision);
        Mesh->SetCastShadow(false);
        Mesh->SetMobility(EComponentMobility::Movable);
    }
    for (int32 Index = 0; Index < UE_ARRAY_COUNT(StationIds); ++Index)
    {
        Stations.Add({StationIds[Index], StationNames[Index]});
    }
}

void ATrafficNetworkValidation::BeginPlay()
{
    Super::BeginPlay();
    const TCHAR* Args = FCommandLine::Get();
    FParse::Value(Args, TEXT("TrafficEndpoint="), Endpoint);
    FParse::Value(Args, TEXT("TrafficScene="), ScenePath);
    FParse::Value(Args, TEXT("TrafficEvidence="), EvidencePath);
    FParse::Value(Args, TEXT("TrafficScreenshot="), ScreenshotPath);
    FParse::Value(Args, TEXT("TrafficExitAfter="), ExitAfter);
    bBenchmark = FParse::Param(Args, TEXT("TrafficBench100"));
    bCloseView = FParse::Param(Args, TEXT("TrafficClose"));
    if (!EvidencePath.IsEmpty())
    {
        IFileManager::Get().MakeDirectory(*FPaths::GetPath(EvidencePath), true);
        FFileHelper::SaveStringToFile(TEXT("elapsed_s,frames,fps_mean,p95_ms,max_ms,working_set_mib,peak_working_set_mib,width_px,height_px,min_vehicles,min_sumo,max_sumo,road_segments,sampled_projected_centers\n"),
            *EvidencePath, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
    }
    if (DisplayMaterial)
    {
        auto Tint = [this](UInstancedStaticMeshComponent* Mesh, const TCHAR* Hex)
        {
            Mesh->CreateDynamicMaterialInstance(0, DisplayMaterial)->SetVectorParameterValue(TEXT("Color"), Color(Hex));
        };
        Tint(Roads, TEXT("607C8B"));
        Tint(Ground, TEXT("23383C"));
        Tint(Anchors, TEXT("65CAFC"));
        Tint(RecordedCars, TEXT("8DF6CD"));
        Tint(LoadCars, TEXT("F0CB82"));
    }
    LoadScene();
    GetWorldTimerManager().SetTimer(PollTimer, this, &ATrafficNetworkValidation::Fetch, 3.0f, true);
    Fetch();
    Started = LastFrameAt = FPlatformTime::Seconds();
    LastReportAt = Started + 15.0;
}

void ATrafficNetworkValidation::EndPlay(EEndPlayReason::Type EndPlayReason)
{
    GetWorldTimerManager().ClearTimer(PollTimer);
    if (PendingRequest.IsValid())
    {
        PendingRequest->OnProcessRequestComplete().Unbind();
        PendingRequest->CancelRequest();
        PendingRequest.Reset();
    }
    Super::EndPlay(EndPlayReason);
}

void ATrafficNetworkValidation::SetObservationError(const FString& Error)
{
    Observations = Error;
    for (FStation& Station : Stations)
    {
        Station.Status = TEXT("--");
        for (FDirection& Direction : Station.Directions) Direction = FDirection();
    }
}

void ATrafficNetworkValidation::Fetch()
{
    if (PendingRequest.IsValid()) return;
    PendingRequest = FHttpModule::Get().CreateRequest();
    PendingRequest->SetURL(Endpoint);
    PendingRequest->SetVerb(TEXT("GET"));
    PendingRequest->SetTimeout(2.5f);
    PendingRequest->OnProcessRequestComplete().BindUObject(this, &ATrafficNetworkValidation::OnResponse);
    if (!PendingRequest->ProcessRequest())
    {
        PendingRequest.Reset();
        SetObservationError(TEXT("CONNECTION_ERROR"));
    }
}

void ATrafficNetworkValidation::OnResponse(FHttpRequestPtr Request, FHttpResponsePtr Response, bool bSucceeded)
{
    PendingRequest.Reset();
    const int32 Code = Response.IsValid() ? Response->GetResponseCode() : 0;
    if (!bSucceeded || !Response.IsValid()) SetObservationError(TEXT("CONNECTION_ERROR"));
    else if (Code != 200) SetObservationError(FString::Printf(TEXT("SOURCE_ERROR HTTP %d"), Code));
    else if (!ParseObservations(Response->GetContentAsString())) SetObservationError(TEXT("INVALID_RESPONSE"));

    TArray<FString> Rows;
    for (const FStation& Station : Stations)
    {
        Rows.Add(FString::Printf(TEXT("%d=%s[%s;%s]"), Station.Id, *Station.Status,
            *Station.Directions[0].Measures, *Station.Directions[1].Measures));
    }
    UE_LOG(LogTrafficNetwork, Display, TEXT("HTTP=%d %s %s"), Code, *Observations, *FString::Join(Rows, TEXT(" ")));
}

bool ATrafficNetworkValidation::ParseObservations(const FString& Json)
{
    TSharedPtr<FJsonObject> Root;
    const TArray<TSharedPtr<FJsonValue>>* Rows = nullptr;
    FString Source;
    FDateTime Evaluated;
    const FDateTime Now = FDateTime::UtcNow();
    if (!FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Json), Root) || !Root.IsValid()
        || !Root->TryGetStringField(TEXT("source"), Source) || (Source != TEXT("digitraffic") && Source != TEXT("recorded"))
        || !IsoTime(*Root, TEXT("evaluated_at"), Evaluated) || FMath::Abs((Now - Evaluated).GetTotalSeconds()) > 20
        || !Root->TryGetArrayField(TEXT("stations"), Rows) || Rows->Num() != Stations.Num()) return false;

    TArray<FStation> Parsed = Stations;
    for (int32 Index = 0; Index < Rows->Num(); ++Index)
    {
        const auto Row = (*Rows)[Index]->AsObject();
        const TArray<TSharedPtr<FJsonValue>>* Directions = nullptr;
        double Id;
        if (!Row || !Number(*Row, TEXT("station_id"), Id, StationIds[Index], StationIds[Index])
            || !Row->TryGetArrayField(TEXT("directions"), Directions) || Directions->Num() != 2) return false;
        FStation& Station = Parsed[Index];
        bool bInvalid = false, bStale = false;
        for (int32 D = 0; D < 2; ++D)
        {
            const auto Direction = (*Directions)[D]->AsObject();
            FDirection& Out = Station.Directions[D];
            FDateTime FlowAt, SpeedAt;
            double DirectionNumber, Flow, Speed;
            if (!Direction || !Number(*Direction, TEXT("direction"), DirectionNumber, D + 1, D + 1)
                || !Direction->TryGetStringField(TEXT("quality"), Out.Quality)) return false;
            const bool bFlow = Number(*Direction, TEXT("flow_veh_h"), Flow, 0, 100000);
            const bool bNoTraffic = bFlow && Flow == 0;
            const bool bSpeed = Number(*Direction, TEXT("speed_kmh"), Speed, 0, 250) && !bNoTraffic;
            const bool bFlowTime = IsoTime(*Direction, TEXT("flow_measured_at"), FlowAt);
            const bool bSpeedTime = IsoTime(*Direction, TEXT("speed_measured_at"), SpeedAt);
            const double FlowAge = bFlowTime ? (Now - FlowAt).GetTotalSeconds() : -31;
            const double SpeedAge = bSpeedTime ? (Now - SpeedAt).GetTotalSeconds() : -31;
            const bool bBad = Out.Quality == TEXT("INVALID") || !bFlow || (!bSpeed && !bNoTraffic)
                || FlowAge < -30 || SpeedAge < -30;
            const bool bOld = FMath::Max(FlowAge, SpeedAge) > 600;
            Out.Quality = bBad ? TEXT("INVALID") : bOld ? TEXT("STALE") : bNoTraffic ? TEXT("NO_TRAFFIC") : TEXT("OK");
            Out.Measures = FString::Printf(TEXT("%s / %s"), bFlow && !bBad ? *FString::Printf(TEXT("%.0f"), Flow) : TEXT("--"),
                bSpeed && !bBad ? *FString::Printf(TEXT("%.0f"), Speed) : TEXT("--"));
            Out.Times = FString::Printf(TEXT("%s / %s"), bFlowTime ? *FlowAt.ToString(TEXT("%H:%M:%S")) : TEXT("--"),
                bSpeedTime ? *SpeedAt.ToString(TEXT("%H:%M:%S")) : TEXT("--"));
            bInvalid |= bBad;
            bStale |= bOld;
        }
        const bool bReplay = Source == TEXT("recorded");
        Station.Status = bInvalid ? TEXT("INVALID") : bStale ? TEXT("STALE") : bReplay ? TEXT("REPLAY") : TEXT("LIVE");
    }
    Stations = MoveTemp(Parsed);
    Observations = FString::Printf(TEXT("%s | checked %s UTC"), Source == TEXT("digitraffic")
        ? TEXT("DIGITRAFFIC LIVE FEED") : TEXT("DIGITRAFFIC RECORDING"), *Evaluated.ToString(TEXT("%H:%M:%S")));
    return true;
}

void ATrafficNetworkValidation::LoadScene()
{
    if (ScenePath.IsEmpty())
    {
        ScenePath = FPaths::ProjectContentDir() / TEXT("TrafficValidation/scene.json");
        if (!FPaths::FileExists(ScenePath))
            ScenePath = FPaths::ProjectDir() / TEXT("../../Data/preflight_20261208/sumo/scene.json");
    }
    FString Json, System;
    TSharedPtr<FJsonObject> Root;
    const TArray<TSharedPtr<FJsonValue>>* RoadsJson = nullptr;
    const TArray<TSharedPtr<FJsonValue>>* FramesJson = nullptr;
    double Longitude = 0, Latitude = 0;
    if (!FFileHelper::LoadFileToString(Json, *ScenePath)
        || !FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Json), Root) || !Root.IsValid()
        || !Root->TryGetStringField(TEXT("coordinate_system"), System) || System != TEXT("local_meters")
        || !Number(*Root, TEXT("origin_lon"), Longitude, -180, 180) || !Number(*Root, TEXT("origin_lat"), Latitude, -90, 90)
        || !Root->TryGetStringField(TEXT("scenario"), Scenario)
        || !Root->TryGetArrayField(TEXT("roads"), RoadsJson)
        || !Root->TryGetArrayField(TEXT("frames"), FramesJson))
    {
        Scenario = TEXT("SCENE MISSING OR INVALID");
        UE_LOG(LogTrafficNetwork, Error, TEXT("Could not load scene %s"), *ScenePath);
        return;
    }

    for (const auto& RoadJson : *RoadsJson)
    {
        const auto Road = RoadJson->AsObject();
        const TArray<TSharedPtr<FJsonValue>>* Points;
        double Width;
        if (!Road || !Number(*Road, TEXT("width_m"), Width, 0.5, 100) || !Road->TryGetArrayField(TEXT("points"), Points)) continue;
        FVector Previous;
        bool bHasPrevious = false;
        for (const auto& PointJson : *Points)
        {
            const TArray<TSharedPtr<FJsonValue>>* Point;
            double X, Y, Z;
            if (!PointJson->TryGetArray(Point) || Point->Num() != 3 || !(*Point)[0]->TryGetNumber(X)
                || !(*Point)[1]->TryGetNumber(Y) || !(*Point)[2]->TryGetNumber(Z)
                || !FMath::IsFinite(X) || !FMath::IsFinite(Y) || !FMath::IsFinite(Z))
            {
                bHasPrevious = false;
                continue;
            }
            const FVector Current = FVector(X, Y, Z) * MetersToCentimeters;
            if (bHasPrevious && FVector::DistSquared(Previous, Current) > 1.0)
            {
                const FVector Delta = Current - Previous;
                Roads->AddInstance(FTransform(Delta.Rotation(), (Current + Previous) * 0.5 - FVector(0, 0, 15),
                    FVector(Delta.Length() / MetersToCentimeters + 0.3, Width, 0.3)));
                RoadSegments.Add({Previous, Current});
                RoadBounds += Previous;
                RoadBounds += Current;
            }
            Previous = Current;
            bHasPrevious = true;
        }
    }
    if (!RoadBounds.IsValid)
    {
        Scenario = TEXT("SCENE HAS NO VALID ROADS");
        return;
    }

    int32 MaxCars = 0;
    for (const auto& FrameJson : *FramesJson)
    {
        const auto Frame = FrameJson->AsObject();
        const TArray<TSharedPtr<FJsonValue>>* Vehicles;
        double Time;
        if (!Frame || !Number(*Frame, TEXT("time_s"), Time, 0, 86400)
            || (!Frames.IsEmpty() && Time <= Frames.Last().Time) || !Frame->TryGetArrayField(TEXT("vehicles"), Vehicles)) continue;
        FFrame& Out = Frames.AddDefaulted_GetRef();
        Out.Time = Time;
        for (const auto& VehicleJson : *Vehicles)
        {
            const auto Vehicle = VehicleJson->AsObject();
            double X, Y, Z, Yaw;
            FString Id;
            if (!Vehicle || !Vehicle->TryGetStringField(TEXT("id"), Id) || Id.IsEmpty()
                || !Number(*Vehicle, TEXT("x_m"), X, -50000, 50000) || !Number(*Vehicle, TEXT("y_m"), Y, -50000, 50000)
                || !Number(*Vehicle, TEXT("z_m"), Z, -5000, 5000) || !Number(*Vehicle, TEXT("yaw_deg"), Yaw, -360, 360)) continue;
            Out.Vehicles.Add(MoveTemp(Id), {FVector(X, Y, Z) * MetersToCentimeters, Yaw});
        }
        MaxCars = FMath::Max(MaxCars, Out.Vehicles.Num());
    }

    CloseCenter = RoadBounds.GetCenter();
    const TArray<TSharedPtr<FJsonValue>>* AnchorsJson;
    int32 AnchorCount = 0;
    if (Root->TryGetArrayField(TEXT("anchors"), AnchorsJson))
    {
        for (const auto& AnchorJson : *AnchorsJson)
        {
            const auto Anchor = AnchorJson->AsObject();
            double Id, X, Y, Z;
            if (!Anchor || !Number(*Anchor, TEXT("id"), Id, 23011, 23011)
                || !Number(*Anchor, TEXT("x_m"), X, -50000, 50000) || !Number(*Anchor, TEXT("y_m"), Y, -50000, 50000)
                || !Number(*Anchor, TEXT("z_m"), Z, -5000, 5000)) continue;
            const FVector At = FVector(X, Y, Z) * MetersToCentimeters;
            CloseCenter = At;
            Anchors->AddInstance(FTransform(FRotator::ZeroRotator, At + FVector(0, 0, 580), FVector(3, 3, 12)));
            ++AnchorCount;
        }
    }

    const FVector Size = RoadBounds.GetSize() / MetersToCentimeters;
    Ground->AddInstance(FTransform(FRotator::ZeroRotator, RoadBounds.GetCenter() - FVector(0, 0, 105),
        FVector(Size.X * 3 + 900, Size.Y * 3 + 900, 1.5)));
    for (int32 Index = 0; Index < (bBenchmark ? FMath::Min(MaxCars, BenchmarkVehicles) : MaxCars); ++Index)
    {
        RecordedTransforms.Add(HiddenTransform);
        RecordedCars->AddInstance(HiddenTransform);
    }
    if (bBenchmark)
    {
        for (int32 Index = 0; Index < BenchmarkVehicles; ++Index)
        {
            LoadTransforms.Add(HiddenTransform);
            LoadCars->AddInstance(HiddenTransform);
        }
    }

    UE_LOG(LogTrafficNetwork, Display, TEXT("Scene=%s origin=(%.6f,%.6f) segments=%d frames=%d max_sumo=%d station_23011_anchors=%d mode=%s benchmark=%d"),
        *ScenePath, Longitude, Latitude, RoadSegments.Num(), Frames.Num(), MaxCars, AnchorCount, *Scenario, bBenchmark);
}

void ATrafficNetworkValidation::SetCamera(bool bClose)
{
    const FVector Size = RoadBounds.GetSize();
    const double Width = bClose ? 99000.0 : FMath::Max(Size.Y * 2.0, Size.X * 2.05);
    const FVector At = bClose ? CloseCenter : RoadBounds.GetCenter();
    Camera->SetActorLocationAndRotation(At + FVector(bClose ? -20200 : 0, -Width * 0.18, 50000),
        FRotator(bClose ? -68 : -90, 0, 0));
    UCameraComponent* Lens = Camera->GetCameraComponent();
    Lens->SetProjectionMode(ECameraProjectionMode::Orthographic);
    Lens->SetOrthoWidth(Width);
    Lens->bConstrainAspectRatio = false;
    bCloseView = bClose;
}

void ATrafficNetworkValidation::ShowFrame(double Seconds)
{
    RecordedCount = 0;
    if (!Frames.IsEmpty())
    {
        const double Duration = Frames.Last().Time - Frames[0].Time;
        PlaybackTime = Frames[0].Time + (Duration > 0 ? FMath::Fmod(Seconds, Duration) : 0);
        if (Frames[FrameIndex].Time > PlaybackTime) FrameIndex = 0;
        while (FrameIndex + 1 < Frames.Num() && Frames[FrameIndex + 1].Time <= PlaybackTime) ++FrameIndex;
        const FFrame& Frame = Frames[FrameIndex];
        const FFrame& Next = Frames[FMath::Min(FrameIndex + 1, Frames.Num() - 1)];
        const double Alpha = Next.Time > Frame.Time ? (PlaybackTime - Frame.Time) / (Next.Time - Frame.Time) : 0;
        for (const auto& Entry : Frame.Vehicles)
        {
            if (RecordedCount == RecordedTransforms.Num()) break;
            const FVehicle& Vehicle = Entry.Value;
            const FVehicle* Target = Next.Vehicles.Find(Entry.Key);
            const FVector At = Target ? FMath::Lerp(Vehicle.Location, Target->Location, Alpha) : Vehicle.Location;
            const double Yaw = Target ? Vehicle.Yaw + FMath::FindDeltaAngleDegrees(Vehicle.Yaw, Target->Yaw) * Alpha : Vehicle.Yaw;
            RecordedTransforms[RecordedCount++] = CarTransform(At, Yaw);
        }
        for (int32 Index = RecordedCount; Index < RecordedTransforms.Num(); ++Index) RecordedTransforms[Index] = HiddenTransform;
        if (!RecordedTransforms.IsEmpty()) RecordedCars->BatchUpdateInstancesTransforms(0, RecordedTransforms, false, true, true);
    }

    SyntheticCount = bBenchmark ? BenchmarkVehicles - RecordedCount : 0;
    for (int32 Index = 0; Index < LoadTransforms.Num(); ++Index)
    {
        // 부하 차량은 실제 SUMO 궤적과 색상·계수를 분리한다.
        const FRoadSegment& Segment = RoadSegments[(Index * 53) % RoadSegments.Num()];
        const double Length = FVector::Dist(Segment.Start, Segment.End);
        const double Alpha = FMath::Fmod(Index * 0.37 + Seconds * 1100 / Length, 1.0);
        LoadTransforms[Index] = Index < SyntheticCount
            ? CarTransform(FMath::Lerp(Segment.Start, Segment.End, Alpha), (Segment.End - Segment.Start).Rotation().Yaw)
            : HiddenTransform;
    }
    if (!LoadTransforms.IsEmpty()) LoadCars->BatchUpdateInstancesTransforms(0, LoadTransforms, false, true, true);
}

void ATrafficNetworkValidation::Tick(float DeltaSeconds)
{
    Super::Tick(DeltaSeconds);
    const double Now = FPlatformTime::Seconds();
    const double Elapsed = Now - Started;
    APlayerController* Player = GetWorld()->GetFirstPlayerController();
    if (RoadBounds.IsValid && Player)
    {
        if (!Camera)
        {
            Camera = GetWorld()->SpawnActor<ACameraActor>();
            SetCamera(bCloseView);
            Player->SetViewTarget(Camera);
        }
        if (Player->WasInputKeyJustPressed(EKeys::One)) SetCamera(false);
        if (Player->WasInputKeyJustPressed(EKeys::Two)) SetCamera(true);
        ShowFrame(Elapsed);
    }
    if (!ScreenshotPath.IsEmpty() && Elapsed > 12)
    {
        const FString Output = MoveTemp(ScreenshotPath);
        ScreenshotPath.Reset();
        FScreenshotRequest::RequestScreenshot(Output, true, false);
    }
    if (!EvidencePath.IsEmpty() && Elapsed > 15) SamplePerformance(Now);
    LastFrameAt = Now;
    if (ExitAfter > 0 && Elapsed >= ExitAfter) FPlatformMisc::RequestExit(false);
}

void ATrafficNetworkValidation::SamplePerformance(double Now)
{
    FrameTimes.Add((Now - LastFrameAt) * 1000);
    LowestVisible = FMath::Min(LowestVisible, RecordedCount + SyntheticCount);
    LowestRecorded = FMath::Min(LowestRecorded, RecordedCount);
    PeakRecorded = FMath::Max(PeakRecorded, RecordedCount);
    if (Now - LastReportAt < 15.0 || FrameTimes.Num() < 2) return;

    double Total = 0;
    for (const double Time : FrameTimes) Total += Time;
    FrameTimes.Sort();
    const FPlatformMemoryStats Memory = FPlatformMemory::GetStats();
    const UGameViewportClient* Viewport = GetWorld()->GetGameViewport();
    const FIntPoint Pixels = Viewport && Viewport->Viewport ? Viewport->Viewport->GetSizeXY() : FIntPoint::ZeroValue;
    int32 ProjectedCenters = 0;
    if (const APlayerController* Player = GetWorld()->GetFirstPlayerController(); Player && Pixels.X > 0 && Pixels.Y > 0)
    {
        const float Scale = FMath::Min(Pixels.X / 1580.0f, Pixels.Y / 850.0f);
        const auto CountProjected = [&](const TArray<FTransform>& Transforms, int32 Count)
        {
            for (int32 Index = 0; Index < Count; ++Index)
            {
                FVector2D Point;
                // 화면 전체와 HUD 가림 영역을 제외한 차량 중심만 센다.
                if (Player->ProjectWorldLocationToScreen(Transforms[Index].GetLocation(), Point)
                    && Point.X >= 645 * Scale && Point.X < Pixels.X
                    && Point.Y >= 132 * Scale && Point.Y < Pixels.Y - 91 * Scale) ++ProjectedCenters;
            }
        };
        CountProjected(RecordedTransforms, RecordedCount);
        CountProjected(LoadTransforms, SyntheticCount);
    }
    constexpr double Mib = 1024.0 * 1024.0;
    const FString Result = FString::Printf(TEXT("%.3f,%d,%.3f,%.3f,%.3f,%.2f,%.2f,%d,%d,%d,%d,%d,%d,%d\n"),
        Now - Started, FrameTimes.Num(), 1000 * FrameTimes.Num() / Total, FrameTimes[FMath::CeilToInt(FrameTimes.Num() * 0.95) - 1],
        FrameTimes.Last(), Memory.UsedPhysical / Mib, Memory.PeakUsedPhysical / Mib, Pixels.X, Pixels.Y,
        LowestVisible, LowestRecorded, PeakRecorded, RoadSegments.Num(), ProjectedCenters);
    FFileHelper::SaveStringToFile(Result, *EvidencePath, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM, &IFileManager::Get(), FILEWRITE_Append);
    UE_LOG(LogTrafficNetwork, Display, TEXT("Sample %d %s"), ++Reports, *Result.TrimEnd());
    LastReportAt = Now;
    FrameTimes.Reset();
    LowestVisible = LowestRecorded = MAX_int32;
    PeakRecorded = 0;
}

ATrafficNetworkMode::ATrafficNetworkMode()
{
    DefaultPawnClass = nullptr;
    HUDClass = ATrafficNetworkHud::StaticClass();
}

void ATrafficNetworkHud::DrawHUD()
{
    Super::DrawHUD();
    if (!Canvas) return;
    TActorIterator<ATrafficNetworkValidation> It(GetWorld());
    if (!It) return;
    const ATrafficNetworkValidation& Traffic = **It;
    const float Scale = FMath::Min(Canvas->ClipX / 1580.0f, Canvas->ClipY / 850.0f);
    const float W = Canvas->ClipX / Scale;
    const float H = Canvas->ClipY / Scale;
    const FLinearColor Text = Color(TEXT("EFF7F8"));
    const FLinearColor Muted = Color(TEXT("B1BCC3"));
    const FLinearColor Panel = Color(TEXT("111D24"));
    const FLinearColor Line = Color(TEXT("30444F"));
    const auto Rect = [this, Scale](const FLinearColor& Fill, float X, float Y, float Width, float Height)
    {
        DrawRect(Fill, X * Scale, Y * Scale, Width * Scale, Height * Scale);
    };
    const auto Print = [this, Scale](const FString& Value, const FLinearColor& Fill, float X, float Y, float Size = 1.0f)
    {
        DrawText(Value, Fill, X * Scale, Y * Scale, GEngine->GetSmallFont(), Scale * Size);
    };

    Rect(Panel, 24, 24, 620, 654);
    Rect(Color(TEXT("69BCC7")), 24, 24, 620, 3);
    Print(TEXT("HELSINKI  /  RING I"), Text, 42, 41, 2.0f);
    Print(Traffic.Observations, StatusColor(Traffic.Observations), 43, 78, 1.2f);
    Print(TEXT("STATION"), Muted, 43, 122);
    Print(TEXT("D1  VEH/H / KM/H"), Muted, 218, 122);
    Print(TEXT("D2  VEH/H / KM/H"), Muted, 370, 122);
    Print(TEXT("STATUS"), Muted, 520, 122);
    for (int32 Index = 0; Index < Traffic.Stations.Num(); ++Index)
    {
        const auto& Station = Traffic.Stations[Index];
        const float Y = 148 + Index * 47;
        Rect(Line, 42, Y, 582, 1);
        Print(Station.Name, Text, 43, Y + 6, 1.22f);
        Print(FString::FromInt(Station.Id), Muted, 43, Y + 27);
        Print(Station.Status, StatusColor(Station.Status), 520, Y + 8, 1.12f);
        for (int32 D = 0; D < 2; ++D)
        {
            const auto& Direction = Station.Directions[D];
            const float X = 218 + D * 152;
            const bool bAged = Direction.Quality == TEXT("STALE") || Direction.Quality == TEXT("INVALID");
            Print(Direction.Measures, bAged ? StatusColor(Direction.Quality) : Text, X, Y + 6, 1.18f);
            Print(Direction.Times, Muted, X, Y + 27, 0.89f);
            if (Direction.Quality == TEXT("NO_TRAFFIC")) Print(TEXT("NO TRAFFIC"), Muted, X + 63, Y + 9, 0.84f);
        }
    }
    Print(TEXT("Measured UTC, flow / speed  |  stale after 10 min"), Muted, 43, 635);
    Print(TEXT("Values are aggregated sensor observations."), Muted, 43, 654);

    Rect(Panel, 674, 24, W - 698, 108);
    Print(TEXT("VARTIOKYLÄ ROAD MODEL"), Text, 692, 39, 1.8f);
    Print(FString::Printf(TEXT("%s  |  %d road segments  |  %.1f s"), *Traffic.Scenario, Traffic.RoadSegments.Num(), Traffic.PlaybackTime),
        Muted, 693, 74, 1.15f);
    Print(FString::Printf(TEXT("%d SUMO replay vehicles"), Traffic.RecordedCount), Color(TEXT("8DF6CD")), 693, 101, 1.16f);
    if (Traffic.SyntheticCount) Print(FString::Printf(TEXT("%d synthetic load vehicles"), Traffic.SyntheticCount), Color(TEXT("F0CB82")), 941, 101, 1.16f);
    Rect(Panel, 674, H - 91, W - 698, 67);
    Print(TEXT("OpenStreetMap contributors  |  Digiroad detector  |  SUMO recorded simulation  |  local metres"), Muted, 692, H - 78, 1.03f);
    Print(TEXT("1  Overview     2  Detector close-up     East up / North right"), Text, 692, H - 51, 1.1f);
}
