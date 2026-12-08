#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "GameFramework/GameModeBase.h"
#include "GameFramework/HUD.h"
#include "HttpFwd.h"
#include "TrafficNetworkValidation.generated.h"

class ACameraActor;
class UInstancedStaticMeshComponent;
class UMaterialInterface;

UCLASS()
class TRAFFICTWIN_API ATrafficNetworkValidation : public AActor
{
    GENERATED_BODY()

public:
    ATrafficNetworkValidation();
    void Tick(float DeltaSeconds) override;

    UPROPERTY(EditAnywhere, Category = "Traffic validation")
    TObjectPtr<UMaterialInterface> DisplayMaterial;

protected:
    void BeginPlay() override;
    void EndPlay(const EEndPlayReason::Type EndPlayReason) override;

private:
    friend class ATrafficNetworkHud;

    struct FDirection
    {
        FString Measures = TEXT("-- / --");
        FString Times = TEXT("-- / --");
        FString Quality;
    };

    struct FStation
    {
        int32 Id;
        FString Name;
        FString Status = TEXT("WAITING");
        FDirection Directions[2];
    };

    struct FVehicle
    {
        FVector Location;
        double Yaw;
    };

    struct FFrame
    {
        double Time;
        TMap<FString, FVehicle> Vehicles;
    };

    struct FRoadSegment
    {
        FVector Start;
        FVector End;
    };

    void Fetch();
    void OnResponse(FHttpRequestPtr Request, FHttpResponsePtr Response, bool bSucceeded);
    bool ParseObservations(const FString& Json);
    void SetObservationError(const FString& Error);
    void LoadScene();
    void ShowFrame(double Seconds);
    void SetCamera(bool bClose);
    void SamplePerformance(double Now);

    UPROPERTY()
    TObjectPtr<UInstancedStaticMeshComponent> Roads;
    UPROPERTY()
    TObjectPtr<UInstancedStaticMeshComponent> Ground;
    UPROPERTY()
    TObjectPtr<UInstancedStaticMeshComponent> Anchors;
    UPROPERTY()
    TObjectPtr<UInstancedStaticMeshComponent> RecordedCars;
    UPROPERTY()
    TObjectPtr<UInstancedStaticMeshComponent> LoadCars;
    UPROPERTY()
    TObjectPtr<ACameraActor> Camera;

    FTimerHandle PollTimer;
    FHttpRequestPtr PendingRequest;
    FString Endpoint = TEXT("http://127.0.0.1:8766/traffic");
    FString Observations = TEXT("WAITING FOR DIGITRAFFIC");
    FString Scenario = TEXT("WAITING FOR SCENE");
    FString ScenePath;
    FString EvidencePath;
    FString ScreenshotPath;
    TArray<FStation> Stations;
    TArray<FFrame> Frames;
    TArray<FRoadSegment> RoadSegments;
    TArray<FTransform> RecordedTransforms;
    TArray<FTransform> LoadTransforms;
    TArray<double> FrameTimes;
    FBox RoadBounds = FBox(ForceInit);
    FVector CloseCenter = FVector::ZeroVector;
    double Started = 0.0;
    double LastFrameAt = 0.0;
    double LastReportAt = 0.0;
    double ExitAfter = 0.0;
    double PlaybackTime = 0.0;
    int32 FrameIndex = 0;
    int32 RecordedCount = 0;
    int32 SyntheticCount = 0;
    int32 Reports = 0;
    int32 LowestVisible = MAX_int32;
    int32 PeakRecorded = 0;
    int32 LowestRecorded = MAX_int32;
    bool bBenchmark = false;
    bool bCloseView = false;
};

UCLASS()
class ATrafficNetworkHud : public AHUD
{
    GENERATED_BODY()
    void DrawHUD() override;
};

UCLASS()
class TRAFFICTWIN_API ATrafficNetworkMode : public AGameModeBase
{
    GENERATED_BODY()

public:
    ATrafficNetworkMode();
};
