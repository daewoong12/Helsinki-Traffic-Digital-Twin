#include "Misc/AutomationTest.h"
#include "TrafficHttpDisplay.h"

#if WITH_DEV_AUTOMATION_TESTS
IMPLEMENT_SIMPLE_AUTOMATION_TEST(FTrafficResponseTest, "TrafficTwin.Http.ResponseSafety",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FTrafficResponseTest::RunTest(const FString& Parameters)
{
    const FString Payload = TEXT(R"({"station_id":23011,"status":"LIVE","source":"digitraffic","evaluated_at":"2026-12-08T00:40:00Z","directions":[{"direction":1,"quality":"OK","flow_veh_h":120,"speed_kmh":53,"flow_measured_at":"2026-12-08T00:39:00Z","speed_measured_at":"2026-12-08T00:38:00Z"},{"direction":2,"quality":"OK","flow_veh_h":240,"speed_kmh":61,"flow_measured_at":"2026-12-08T00:39:00Z","speed_measured_at":"2026-12-08T00:39:00Z"}]})");
    const FDateTime Now(2026, 12, 8, 0, 40);
    FString Text;
    FColor Color;
    TestTrue(TEXT("Valid response accepted"), ATrafficHttpDisplay::ParsePayload(Payload, Now, Text, Color));
    TestTrue(TEXT("Both rates displayed"), Text.Contains(TEXT("120 veh/h")) && Text.Contains(TEXT("240 veh/h")));
    TestEqual(TEXT("Live is green"), Color, FColor::Green);
    TestFalse(TEXT("Malformed JSON rejected"), ATrafficHttpDisplay::ParsePayload(TEXT("{bad"), Now, Text, Color));
    TestFalse(TEXT("Old HTTP body rejected"), ATrafficHttpDisplay::ParsePayload(Payload, Now + FTimespan::FromMinutes(1), Text, Color));
    TestFalse(TEXT("Replay cannot claim live"), ATrafficHttpDisplay::ParsePayload(Payload.Replace(TEXT("digitraffic"), TEXT("recorded")), Now, Text, Color));
    const FString Stale = Payload.Replace(TEXT("00:38:00Z"), TEXT("00:10:00Z"));
    TestTrue(TEXT("Old sensor still displayable"), ATrafficHttpDisplay::ParsePayload(Stale, Now, Text, Color));
    TestTrue(TEXT("Client independently marks stale sensor"), Text.Contains(TEXT("STALE")) && Color != FColor::Green);
    const FString StaleZeroFlow = Stale.Replace(TEXT("\"status\":\"LIVE\""), TEXT("\"status\":\"STALE\""))
        .Replace(TEXT("\"quality\":\"OK\""), TEXT("\"quality\":\"STALE\""))
        .Replace(TEXT("\"flow_veh_h\":120"), TEXT("\"flow_veh_h\":0"))
        .Replace(TEXT("\"speed_kmh\":53"), TEXT("\"speed_kmh\":null"));
    TestTrue(TEXT("Stale zero flow accepts unavailable speed"), ATrafficHttpDisplay::ParsePayload(StaleZeroFlow, Now, Text, Color));
    TestTrue(TEXT("Stale zero flow is labelled and hides carried speed"), Text.Contains(TEXT("STALE")) && Text.Contains(TEXT("0 veh/h | N/A km/h")));
    return true;
}
#endif
