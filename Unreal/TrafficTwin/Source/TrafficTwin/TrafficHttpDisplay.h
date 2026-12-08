#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "HttpFwd.h"
#include "TrafficHttpDisplay.generated.h"

UCLASS()
class TRAFFICTWIN_API ATrafficHttpDisplay : public AActor
{
    GENERATED_BODY()

public:
    ATrafficHttpDisplay();
    virtual void Tick(float DeltaSeconds) override;

    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Traffic")
    FString Endpoint = TEXT("http://127.0.0.1:8765/traffic");

    UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Traffic")
    FString StatusText = TEXT("WAITING - no observation received");

    UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Traffic")
    int32 ResponsesReceived = 0;

    UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Traffic")
    int32 LastHttpStatus = 0;

    static bool ParsePayload(const FString& Json, const FDateTime& Now, FString& Text, FColor& Color);

protected:
    virtual void BeginPlay() override;
    virtual void EndPlay(const EEndPlayReason::Type EndPlayReason) override;

private:
    void Fetch();
    void OnResponse(FHttpRequestPtr Request, FHttpResponsePtr Response, bool bSucceeded);
    FTimerHandle PollTimer;
    FHttpRequestPtr PendingRequest;
    FColor StatusColor = FColor::Yellow;
};
